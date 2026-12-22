"""self_review.py — 每日定时自省（add-daily-self-review spec）。

每晚本地时间 ``admin.self_review.run_at``（缺省 02:00）后，由 Administrator
通道执行一次工作回顾：聚合 [last_run_at, now] 增量窗口的数据摘要（首跑
回退 24h；STATE 终态 / runs 统计 / admin 告警与处置 / 日志 ERROR / 近 3 日
git 提交 / 中途信号六源）→ 发起 ``self-review``
run → 按 resolved 移除已闭环历史条目 + 追加写入项目 ``.fenix/todo.md``
→ 单文件 commit + push。

调度判定挂在 admin_monitor 巡检循环（design D1，不新增线程/定时器）：
每轮巡检检查「enabled && 本地时间 ≥ run_at && 今日未执行」→ 触发。天然
获得补跑（run_at 后首轮巡检即跑）与同日防重复（状态文件 last_run_date）。
失败当日不重试（也写 last_run_date，防风暴），次日 run_at 后自然重试。

自然日触发 + 增量窗口（2026-09-08 用户决策，原地修改）：调度防重复回归
「last_run_date == 今天」，数据聚合与活动判定窗口 = [last_run_at, now]
增量——每天 run_at 检查上次执行以来是否有 SPEC 活动，有则在 run_at 执行，
审查范围即该窗口内产生的 spec/告警/运维记录。取代 24h 滚动窗口（09-08
事故：一次迟到补跑把 24h 锚点拖到白天，此后 02:00 永久失效——滚动窗口
与「每晚 run_at」意图冲突）。无 last_run_at（首跑/旧格式状态文件）回退
24h 窗口；手动触发通道 = 删除状态文件（把 last_run_date 改为昨日仅解除
同日防重复，不重置增量窗口——锚点仍从 last_run_at 起算）。

零活动防护（2026-09-05 用户决策，窗口 09-08 起为增量窗口）：窗口内无任何
SPEC run（``review-`` 前缀自省 run 已排除）→ 不发起 run、不唤醒 admin，
仅在 todo.md 记一句「自上次自省以来无 SPEC 活动，跳过自省。」占位（裸
bullet，不进闭环判定条目），照常提交与写状态文件。

硬约束（spec「禁止自动创建 SPEC」）：本模块及自省链路 MUST NOT 创建
spec/changes 条目、注册 STATE.md 条目或派发任何 agent——产出仅供用户
阅读判定。token 归账到 cost-observability 独立类目（.fenix/cost/），
不写 STATE（避免混入 spec 状态表）。
"""

import ast
import json
import logging
import math
import os
import re
import statistics
import subprocess
import tempfile
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from core.config import ConfigLoader, SELF_REVIEW_DEFAULT_RUN_AT
from core.timelib import from_epoch, now_local, now_utc, parse_ts, to_storage
# todo.md 结构契约单源（code-review item 8455037f0c1f）：日期/小节标题正则、
# 空小节占位、条目四字段标签统一从 core/todo_format.py 别名导入，本模块
# （写入方）与 core/evolution.py（解析方）同源引用，MUST NOT 另立同值副本。
from core.todo_format import (
    EMPTY_MARKER as _EMPTY_MARKER,
    FIELD_LABELS as _FIELD_LABELS,
    TODO_DATE_RE as _TODO_DATE_RE,
    TODO_SECTION_RE as _TODO_SECTION_RE,
)

_logger = logging.getLogger("fenixd.self_review")

# 状态文件（.fenix/self_review_state.json，与 admin_alerts.json 同目录同风格）
STATE_FILE = "self_review_state.json"

# review 输出实例文件前缀：每 run 独立 .fenix/self_review_out-<run_id>.json，
# 与 admin_disposition-<run_id>.json 同模式（并行实例互不覆盖）。写入方
# core/agent_runner/maintenance_runs 引用本常量拼产物路径（code-review
# item e1a91dbd3334 前缀单点接线，改前缀一处生效）。
REVIEW_OUT_PREFIX = "self_review_out-"

# 闭环移除窗口（自省启动时处理「前面 3 天」的记录）：只收集/移除运行日
# D-1..D-3 的条目，更早的历史日期节保留不动。模块常量而非配置键。
CLEANUP_WINDOW_DAYS = 3

# git 提交回看窗口（collect_daily_summary 第 5 节标题与 _collect_recent_commits
# 缺省窗口共用）：与 todo.md 闭环移除窗口（CLEANUP_WINDOW_DAYS）是两个独立
# 概念，独立常量避免调整其一时联动漂移。模块常量而非配置键。
COMMIT_LOOKBACK_DAYS = 3


def _atomic_write_text(path: Path, content: str) -> None:
    """原子写文本文件（mkstemp + fsync + rename，同 state_machine.write_all）。

    todo.md / 状态文件均为整文件回写，裸 write_text 截断重写在进程中途被
    kill 时会留下截断文件（丢既有全部条目 / 增量窗口锚点）；临时文件落在
    目标同目录（保证同一文件系统），rename 原子替换。并发保护仍由调用方
    的 flock 负责，本函数不加锁。

    差异于 ``core/fs_utils.atomic_write_text`` 收口版（code-review item
    e42aabcf003a 指认，刻意保留）：无 chmod（mkstemp 落盘即 0600，todo.md
    属个人日审产物、维持私有权限取向）、无目录 fsync（断电时 rename 目录项
    可能未持久化，属可接受的取舍），且用 os.replace（Windows 目标已存在时 os.rename 抛 WinError 183——v0.1.4 实测 item 4 同类根因，一并归一）。
    fdopen 失败路径已对齐 cbb57806fbfd 先例做显式接管（code-review item
    dfe3cb14b904），非本处刻意差异项。
    """
    fd, tmp_str = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_str)
    try:
        # fdopen 失败路径显式接管（对齐 state_machine._atomic_write_text /
        # signals 先例 cbb57806fbfd）：with 的 close 只在 fdopen 成功后才
        # 生效，fdopen 自身抛错时裸 fd 无人关闭——f 为 None 时兜底 os.close。
        f = None
        try:
            f = os.fdopen(fd, "w", encoding="utf-8")
            f.write(content)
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
        os.replace(str(tmp_path), str(path))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _is_fixture_project(project_root) -> bool:
    """项目是否带 fixture:true 标记（alert-noise-governance 4.1）。

    权威源 = dashboard.yaml 项目条目（fix-fixture-project-alert-noise 落地，
    core/dashboard/registry.py Registry.discover 只读消费，本模块不改动该文
    件）。函数内延迟导入：registry 仅依赖 stdlib+yaml，无反向依赖环，延迟是
    为避免加载序副作用（对齐本模块 ConfigLoader 的延迟导入风格）。

    fail-open（design D4）：registry 读取异常 / 项目不在册 / 标记非布尔真，
    一律按非夹具处理——MUST NOT 因标记异常让日审摘要失效（4.2 行为保持现状）。
    """
    try:
        from core.dashboard.registry import Registry

        root = str(Path(project_root).resolve())
        for p in Registry().discover():
            if p.get("path") == root:
                return p.get("fixture") is True
    except Exception:
        return False
    return False

# 秒挂（instant-hang）签名：错误文本命中即归类为秒挂（claude 启动即死）。
_INSTANT_FAIL_PATTERNS = (
    "No conversation found with session ID",
    "unrecognized_model",
)

# 业务失败标记清单（D1 固化）：result 文本命中即判 failed。
_BUSINESS_FAIL_PATTERNS = (
    "SPEC 内容缺失",
    "spec 内容缺失",
    "无法实现",
    "预算耗尽",
    "预算已耗尽",
    "零交付",
    "零产出",
)

# 失败声明匹配窗口（字符数）：_business_fail_marker 仅在 result 文本前缀窗口内
# 做子串匹配。失败声明固定位于收工摘要开头（「SPEC 内容缺失，…」「预算已耗尽，
# …」），中段的功能词复述（成功摘要叙事里的「预算耗尽发一次性 warning」，实拍
# 位于第 692/1382 字符）不构成失败声明——全文裸词匹配会把完全成功的 run 误降级
# （2026-09-24 日报实拍，同族根因第二次显形）。窗口取 100：容纳「收工自检未
# 通过：」类前缀+声明的组合形态，同时把已知全部误判样本排除在外。
_MARKER_DECLARATION_WINDOW = 100

# 结构性信号词汇（事件行命中即视为失败信号凭据，result 未命中标记时兜底）。
_BUSINESS_FAIL_SIGNALS = (
    "budget-exhausted",
    "spec_content_missing",
    "impl_budget_exhausted",
    "budget exhausted",
    "预算耗尽",
)

# run_id 内嵌开始时间戳（int(time.time())）的匹配模式：剥 -a/-r 退避与重试尾
# （impl-<spec>-<ts>-a1-r1，run_task_track 同形态、同族共享 epoch），使重试
# 产物归窗取开始时刻而非回退 mtime（≈结束时刻）；正则形态对齐
# admin_monitor._spec_from_run_id（dashboard data.get_runs 不认 -rN）。
# 同族接受项（item d698280e9df0，_is_retry_run 注记同款）：本模式只看尾部数字
# 形态，spec 名本身以 9-10 位数字结尾（如 impl-fix-2026112601）会被误认成
# 内嵌开始时间戳归错窗口——仓库现状未见该形态 spec 名，维持接受项；如需
# 收紧可在解析后对时间戳做合理年份区间校验。
_RUN_TS_RE = re.compile(r"-(\d{9,10})(?:-(?:a|r)\d+)*$")


# 结构化条目契约键（_rescue_structured_entry 判定 + dict 渲染共用）：派生自
# 单源 todo_format.FIELD_LABELS 键集（code-review item 1d6ee092cd15），标签
# 契约增删键时抢救门同源演进，MUST NOT 手抄同值副本。
_STRUCTURED_ENTRY_KEYS = {k for _, k in _FIELD_LABELS}


def _rescue_structured_entry(text: str) -> Optional[dict]:
    """dict-repr 字符串 → 结构化条目 dict（仅当解析结果含契约键）。

    历史解析层（09-08 前）把 agent 合规输出的 dict 无差别 str() 成
    dict-repr 字符串，渲染层按旧字符串透传退化为机器形态。此处在渲染
    入口做纵深防御：ast.literal_eval 只接受字面量、不执行代码，解析失败
    或结果非含任一契约键的 dict → None（调用方按旧字符串透传）。
    """
    try:
        obj = ast.literal_eval(text.strip())
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    if isinstance(obj, dict) and _STRUCTURED_ENTRY_KEYS & obj.keys():
        return obj
    return None


def local_today_str() -> str:
    """本地自然日字符串 YYYY-MM-DD（todo 日期节与状态文件均按本地时间）。"""
    return now_local().date().isoformat()


def _iso_to_aware_dt(iso_str: Optional[str]) -> Optional[datetime]:
    """ISO 时间戳（含 Z 后缀）→ aware datetime；解析失败返回 None。

    解析唯一入口 timelib.parse_ts（naive 输入按本地时区解读，唯一策略）；
    返回值带时区。SPEC-B 批①：窗口气泡整体迁 aware UTC，原「aware 折算
    本地后剥时区」收尾退役（原 ``_iso_to_local_dt``），与窗口边界的 aware
    值直接比较；naive→本地解读保持与迁移前同一瞬时。
    """
    return parse_ts(iso_str)


def _in_window(
    dt: Optional[datetime], window_start: datetime, window_end: Optional[datetime] = None
) -> bool:
    """aware datetime 是否落在 [window_start, window_end) 窗口内。

    Args:
        dt: 待判定的 datetime（aware）
        window_start: 窗口下界（aware）
        window_end: 窗口上界（aware）；None 时为实时 now_utc()（兼容既有调用方）
    """
    if dt is None:
        return False
    if window_end is None:
        window_end = now_utc()
    # 左闭右开（code-review 56bb40412eb1）：调度侧把本轮 window_end 写为下轮
    # window_start（_save_state anchor_at=window_end），双端闭区间会让归属
    # 时刻恰等于锚点瞬间的 run 同时落入相邻两轮重复计数；右开后该 run 只归
    # 下轮（下轮 window_start 含等），零漏计、零重计。
    return window_start <= dt < window_end


# 未处理 escalation 龄期提醒阈值（小时）与明细行上限
# （evo-instant-fail-storm-alert-closeout 2.1）
UNHANDLED_ESCALATION_AGING_HOURS = 24
_AGING_DETAIL_MAX_LINES = 5


def _unhandled_escalation_aging(
    records, now_dt: datetime, threshold_hours: int = UNHANDLED_ESCALATION_AGING_HOURS,
    kind=None,
) -> list:
    """全量未 handled escalation 台账的登记龄期盘点（evo-instant-fail-storm-
    alert-closeout 2.1）。

    返回 [(age_hours, record)]，按龄期降序，仅含龄期 ≥ ``threshold_hours``
    的条目。盘点对象集 MUST 是全量未 handled 台账——调度窗口为
    [last_run_at, now] 增量，窗口内明细按构造不可能含超 24 小时条目，复用
    窗口过滤集会使龄期提醒永不触发（design D）。``created`` 缺失/无法解析
    的条目跳过（龄期不可判，不虚报）；非 escalation / 已 handled 条目跳过
    （人工处理与自动收口记录不再提醒）。``now_dt`` 为 aware datetime，由
    调用方注入（纯函数不读时钟）。

    ``kind`` 参数（evo-add-adjudication-choice-coverage-and-stale-nudge
    2.3）：盘点对象 kind 的显式入口，缺省 None 按 ESCALATION——自省摘要
    既有调用零传参、渲染行为逐字不变；admin_monitor 的 24h 附载/72h 升档
    以 ``kind=SIGNAL`` 复用同一龄期判定单源（SIGNAL 类不在自省摘要渲染
    面，由 monitor 侧扫描补足，本参数只扩判定入参、MUST NOT 改变自省
    既有过滤面）。
    """
    from .admin_store import ESCALATION  # noqa: PLC0415

    kind = kind or ESCALATION
    aged = []
    for r in records or []:
        if not isinstance(r, dict):
            continue
        if r.get("kind") != kind or r.get("handled"):
            continue
        created_dt = _iso_to_aware_dt(r.get("created"))
        if created_dt is None:
            continue
        age_hours = (now_dt - created_dt).total_seconds() / 3600.0
        if age_hours >= threshold_hours:
            aged.append((age_hours, r))
    aged.sort(key=lambda pair: pair[0], reverse=True)
    return aged


def _format_escalation_age(hours: float) -> str:
    """龄期人性化展示：< 48h 一位小数小时；≥ 48h「N 天 M 小时」。

    天以上形态的小时部分保留一位小数（code-review item dfde16864761）：
    int 截断会把 48.9h 渲染成「2 天 0 小时」（读作恰好整 2 天），人工核对
    登记时刻产生约 1 小时内的误判；与 <48h 分支的精度口径对齐。
    """
    if hours >= 48:
        return f"{int(hours // 24)} 天 {hours % 24:.1f} 小时"
    return f"{hours:.1f} 小时"


def _render_escalation_aging_lines(
    aged: list,
    fixture: bool = False,
    threshold_hours: int = UNHANDLED_ESCALATION_AGING_HOURS,
) -> List[str]:
    """龄期盘点明细行（evo-instant-fail-storm-alert-closeout 2.1）。

    龄期文案由 ``threshold_hours`` 插值生成（缺省与判定阈值共用
    ``UNHANDLED_ESCALATION_AGING_HOURS`` 单源，避免文案与实际过滤口径漂移）。
    空盘点返回 []（零噪音）；fixture 项目逐条带 [fixture] 标注且注明不计
    待办（与告警读侧过滤同口径，MUST NOT 删除/改写告警记录本身）。
    """
    if not aged:
        return []
    tag = "[fixture] " if fixture else ""
    scope_note = "（验证噪音，不计待办）" if fixture else "（全量台账口径）"
    hours = int(threshold_hours)
    lines = [f"- {tag}超 {hours} 小时未处理提醒: {len(aged)} 条{scope_note}"]
    for age_hours, rec in aged[:_AGING_DETAIL_MAX_LINES]:
        lines.append(
            f"  - {tag}[超{hours}h] 未处理升级 [{rec.get('signal_type')}] "
            f"spec={rec.get('spec')}: 已登记 {_format_escalation_age(age_hours)}"
            f"未处理，请核查收口路径"
        )
    if len(aged) > _AGING_DETAIL_MAX_LINES:
        lines.append(f"  - …另有 {len(aged) - _AGING_DETAIL_MAX_LINES} 条超龄条目未逐条展开")
    return lines


def _parse_run_at(run_at: str, today) -> datetime:
    """把 'HH:MM' 解析为 today（本地 date）当日的本地墙钟并立即转 aware
    （design D2：人类时刻语义——本地 23:00 即当日 15:00Z，配置字面值不变，
    窗口计算全 aware）；非法回退缺省（单源自 core.config.SELF_REVIEW_DEFAULT_RUN_AT）。

    合法性判定复用 ``ConfigLoader.is_valid_hhmm``（与 evolution.next_spec_run_at
    同一单源声明——HH:mm 规则不在本模块另立一份，code-review item
    f57a5d35700b；含单数字小时等非规范形态一律按非法回退，两侧同口径），
    非法值先记 WARNING 留痕再回退，使脏配置可被运维发现。正常链路上游
    ``ConfigLoader.get_self_review_config`` 已按 ``_validated_run_at`` 过滤，
    本判定属防御层，仅拦绕行调用方。
    """
    value = str(run_at)
    # [fenix-ignore:c4c1aefd2a1d] 生产调用方传入的 run_at 均已经上游过滤为合法值
    # （get_self_review_config._validated_run_at / get_code_review_config 回退链），
    # 脏值到不了本防御层，WARNING 无巡检周期重复触发面；上游脏配置留痕已
    # _warn_reader_once 进程级去重，防风暴纪律已在单源处落实。
    if not ConfigLoader.is_valid_hhmm(value):
        _logger.warning(
            "self_review: admin.self_review.run_at 非法（应为 HH:MM）: %r，回退缺省 %s",
            run_at,
            SELF_REVIEW_DEFAULT_RUN_AT,
        )
        value = SELF_REVIEW_DEFAULT_RUN_AT
    hh, mm = (int(x) for x in value.split(":"))
    return datetime(today.year, today.month, today.day, hh, mm, 0).astimezone()


def _run_start_ts(run_id: str) -> Optional[int]:
    """从 run_id 提取内嵌开始时间戳（unix 秒）；无法解析返回 None（回退文件 mtime）。

    同族接受项（_RUN_TS_RE 注记，item d698280e9df0）：spec 名本身以 9-10 位
    数字结尾时会被误认成内嵌开始时间戳——与 _is_retry_run 的已接受边界同族。
    """
    m = _RUN_TS_RE.search(run_id)
    return int(m.group(1)) if m else None


# 尾读字节窗口（code-review item b8a62cb838a0）：_read_run_tail 只取末几行
# 做分类，旧实现却整文件 read_text 把 MB 级转录全量读进内存，而 runs 统计
# /失败样本聚合对窗口内每个 run 各调一次，峰值内存与磁盘读随转录总量线性
# 放大。64KB 与 liveness._TAIL_READ_WINDOW / dashboard _READ_RUN_TAIL_WINDOW
# 同量级，覆盖常规产物尾部（result 终态行 4KB+）。
_RUN_TAIL_WINDOW_BYTES = 64 * 1024

# 尾窗击穿扩窗倍数（code-review item b4f2e8c47390）：窗口内完整行不足（末行
# 超窗，如单条 MB 级 assistant 消息体）时不再回退整文件流读——单条大行击穿
# 窗口即触发与转录总量成正比的 IO 尖峰——而是按此倍数指数扩窗重读，直到凑足
# max_lines 个完整行或窗口覆盖全文件。IO 与尾部所需内容成正比（总读出
# ≈ 4/3 × 终态窗口），重读次数 O(log)。
_RUN_TAIL_WINDOW_GROWTH = 4

# 尾窗上限（code-review item 2dcd297954e3）：指数扩窗不得无界膨胀——凑不足
# max_lines 个完整行且窗口到顶（如末行为数十 MB 单条 assistant 消息体）时
# 停止扩窗，整文件兜底逐行迭代取末几行（只驻留末 max_lines 行，内存与
# 转录总量解耦）。8MB 对齐单条超长消息体的实证量级。
_RUN_TAIL_WINDOW_MAX_BYTES = 8 * 1024 * 1024


def _parse_run_tail_lines(raw_lines) -> list:
    """逐行 JSON 解析 run 产物行（跳过噪声行），只保留 dict 事件。"""
    lines = []
    for line in raw_lines:
        try:
            parsed = json.loads(line)
        except (json.JSONDecodeError, MemoryError, RecursionError):
            # 深嵌套畸形行可令 json.loads 抛 RecursionError/MemoryError（json
            # 模块文档明示，捕获面同 _load_state/_rescue_structured_entry）：
            # 单条坏行只跳过，不让异常沿 _iter_window_classified_runs 上穿
            # check_and_run 顶层兜底、令当日自省整轮记失败（code-review item
            # 95d17243c4ad）
            continue
        if isinstance(parsed, dict):
            lines.append(parsed)
    return lines


def _read_run_tail(path: Path, max_lines: int = 3) -> list:
    """读取 run 产物文件末尾若干行并逐行 JSON 解析（跳过噪声行）。

    尾块读取（对齐 dashboard ``_read_run_lines`` 范式）：seek 到文件尾部
    ``_RUN_TAIL_WINDOW_BYTES`` 字节窗口再按行切，不把整份转录读进内存。
    窗口首片段是从字节窗口切入的上一行残段（起点恰压行尾时为空串；起点恰
    压行首时是一条完整行，也一并丢弃、由扩窗重读补偿行数——结果不变，仅
    偶发一次多余重读），丢弃不解析；丢弃后窗口内完整行不足 max_lines
    （末行超窗，如单条超大 JSON 行）→ 按 ``_RUN_TAIL_WINDOW_GROWTH``
    倍数指数扩窗重读（b4f2e8c47390：
    不回退整文件流读，IO 不再与转录总量成正比），直到凑足行数、窗口覆盖
    全文件或扩窗到 ``_RUN_TAIL_WINDOW_MAX_BYTES`` 上限（到顶仍凑不足 →
    整文件兜底逐行迭代，只驻留末 max_lines 行，内存与转录总量解耦）。返回内容
    与旧整文件 ``read_text().splitlines()[-max_lines:]``
    一致：窗口覆盖全文件（start=0）时不丢弃首行；起点压行尾时空串首片段
    丢弃不占位；位置切片先于解析（噪声行占位）。
    """
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            window = _RUN_TAIL_WINDOW_BYTES
            while True:
                start = max(0, size - window)
                f.seek(start)
                chunk = f.read()
                # 物理行切分再逐段 decode（code-review item 33d13f2e888b，口径
                # 对齐 _read_context_metrics_row 的 split(b"\n")）：str.splitlines
                # 会按 U+2028/U+2029/\x85 等通用换行把行内含这些字面字符的转录
                # 行撕成两段坏行（json 解析双双失败、result 终态行落残段被
                # _classify_run 误判 running）；split(b"\n") 只按落盘换行符切，
                # 行内容原样保留。decode 容错形态同旧（errors="replace"）。
                raw = [
                    seg.decode("utf-8", errors="replace")
                    for seg in chunk.split(b"\n")
                ]
                del chunk  # 切行后立即释放 bytes 引用（避免 bytes+str 双份驻留）
                if raw and not raw[-1]:
                    raw.pop()  # 文件以 \n 收尾的尾空段不产出（同 splitlines 口径）
                if start == 0:
                    # 窗口已覆盖全文件：全量行、不丢首片段（同旧整文件口径）
                    return _parse_run_tail_lines(raw[-max_lines:])
                raw = raw[1:]  # 首片段是残段/空串/压行首时的完整行，丢弃（扩窗补偿）
                if len(raw) >= max_lines:
                    return _parse_run_tail_lines(raw[-max_lines:])
                if window >= _RUN_TAIL_WINDOW_MAX_BYTES:
                    # 扩窗到顶仍凑不足（末行超窗，如单条数十 MB 的 assistant
                    # 消息体）：整文件兜底逐行迭代、经 deque(maxlen) 只驻留末
                    # max_lines 行取末几行（内存 O(最长单行)，与转录总量解耦，
                    # item 7c277bda13c1），窗口不再无界翻倍（语义同旧实现扩窗
                    # 到 start==0 的全文件口径）。逐行迭代天然不含文件以 \n
                    # 收尾的尾空段（同上 split(b"\n") + pop 口径，item
                    # 33d13f2e888b 物理行切分：只剥行尾 \n 分隔符，行内容原样）。
                    f.seek(0)
                    tail = deque(maxlen=max_lines)
                    for seg in f:
                        if seg.endswith(b"\n"):
                            seg = seg[:-1]
                        tail.append(seg.decode("utf-8", errors="replace"))
                    return _parse_run_tail_lines(list(tail))
                window = min(
                    window * _RUN_TAIL_WINDOW_GROWTH, _RUN_TAIL_WINDOW_MAX_BYTES
                )
    except OSError:
        # code-review item 447c5e2e1a26：IO 异常（权限/瞬时锁/读抖动）返回
        # None，与「确为空产物」的 [] 区分——[] 会被 _classify_run 判
        # dropped/empty，把真实存在的 run 计入「丢弃/空」桶污染当日 runs
        # 统计；None 由 _classify_run 按 running（detail=read-error）处理，
        # 与 running 判定同走聚合侧 stale 对账（_reconcile_running_run）。
        return None


# duration_s 合理上界（code-review item f902f5d9dfd2）：单位误写（如纳秒
# 误按秒的 6e11）或 JSON 1e309/Infinity 形态的超大值经 _run_window_attr_ts
# 进入 fail-fast 的 timelib.from_epoch 会抛 ValueError/OverflowError 一路上
# 穿 check_and_run 顶层兜底——当日自省记失败且毒产物留盘使次日续败，对该
# 项目的每日自省形成持续性拒绝。7 天远超单 run 真实时长上界，仅拦异常量级。
_MAX_RUN_DURATION_S = 7 * 86400


def _run_metrics_duration_s(run_file: Path, rows=None) -> Optional[float]:
    """读档案末段最后一条 run_metrics 行的 duration_s（秒；缺失/不合法 → None）。

    终态归属取数（evo-self-review-window-terminal-attribution 1.1）：runner
    收尾恒先落 run_metrics 指标行再落 result 终态行（:494-497 终态邻近窗口
    注记），尾 ``_TERMINAL_ADJACENT_WINDOW`` 行窗口即覆盖末段终态行；attempt
    多段档案同构——末段最后一条 run_metrics 行胜出（在窗行内取末条，防多段
    拼接档案取到前段值）。duration_s 须为非 bool 数值、有限（math.isfinite，
    item f902f5d9dfd2）且 0 < 值 ≤ ``_MAX_RUN_DURATION_S``（7 天上界；数值
    口径与 _metrics_outlier_dims 的 ``_numeric_dim`` 同源，0 是未收尾兜底行
    的占位值，不构成终态证据）。行缺失/字段缺失/类型或有限性/上界不合法 →
    None，调用方回退起点判据（降级留痕收敛在 _run_window_attr_ts 单点）；
    文件不可读（_read_run_tail 返回 None）同样按缺样降级，不抛（取数不阻断
    归窗）。

    ``rows``（code-review item a6e1ff61b92f）：调用方已物化的同参数尾读行
    （_iter_window_runs_rows 归窗与分类共用同一份），传入时零额外 IO；
    None 时按原样自读（直调兼容，语义不变）。
    """
    if rows is None:
        rows = _read_run_tail(run_file, _TERMINAL_ADJACENT_WINDOW)
    if not rows:
        return None
    found = None
    for row in rows:
        if isinstance(row, dict) and row.get("type") == "run_metrics":
            found = row
    if found is None:
        return None
    d = found.get("duration_s")
    # 界判断先于 isfinite（短路序有意）：超大 int（JSON 整数字面量可任意
    # 大）在 math.isfinite 的 float 转换处会抛 OverflowError——上界比较对
    # int 精确无转换，先短路排除超界/inf/NaN 后 isfinite 仅作显式兜底。
    return (
        float(d)
        if _numeric_dim(d) and 0 < d <= _MAX_RUN_DURATION_S and math.isfinite(d)
        else None
    )


def _run_window_attr_ts(
    run_id: str, run_file: Path, mtime_s: Optional[int] = None, tail_rows=None
) -> Optional[float]:
    """run 的窗口归属时刻：终态事件时刻优先，降级回退起点/mtime。

    归窗键改造（evo-self-review-window-terminal-attribution 1.1/1.2）：归属
    键从 run 起点改为终态事件时刻——终态时刻 = run_id 内嵌起点 + 档案
    run_metrics 行 duration_s（自足导出，design 数据面事实）。夜间全仓代码
    审查与自省同一巡检固定先审查后自省、两车道 run_at 同为 00:00，起点归窗
    使审查 run 起点亚秒级早于窗口起点而整只漏计（11-14/15/16 三晚实测累计
    漏 3507.4s）；终态键把深入窗内的 run 归回本窗。

    - 起点可辨（_run_start_ts）且末段 run_metrics duration_s 有效（>0）→
      返回起点 + duration_s（终态时刻，float 秒）。
    - 无 run_metrics 行/duration_s 缺失或解析失败（在飞 run 必然如此）→
      回退起点时刻，logger.debug 降级留痕（不进告警面，spec 需求 2）。
    - 起点不可辨 → 维持既有 mtime 回退（≈终态时刻，``mtime_s`` 由调用方
      透传——两处窗口入口均已 stat 复核，免二次 stat；缺省自取，直调兼容），
      不视为新增降级（改造前既有路径）。

    _iter_window_runs 与 _bounded_per_run_scan 双入口单点同径，runs 统计与
    停滞聚合等全部窗口消费口径不分叉（spec 需求 3）。
    """
    start_ts = _run_start_ts(run_id)
    if start_ts is None:
        if mtime_s is None:
            try:
                mtime_s = int(run_file.stat().st_mtime)
            except OSError:
                return None
        return float(mtime_s)
    # tail_rows（item a6e1ff61b92f）：调用方已物化的尾读行透传 duration 取数，
    # 归窗与分类共享同一份行时单趟遍历每 run 只读一次。
    duration = _run_metrics_duration_s(run_file, rows=tail_rows)
    if duration is None:
        _logger.debug(
            "self_review: run %s 末段无有效 run_metrics duration_s，"
            "窗口归属回退起点时刻（在飞 run 或降级）",
            run_id,
        )
        return float(start_ts)
    return start_ts + duration


def _business_fail_marker(text: str) -> Optional[str]:
    """result 文本是否命中业务失败标记：返回命中短语；未命中返回 None。

    归一化短语清单见 ``_BUSINESS_FAIL_PATTERNS``（D1 固化）。只做子串
    匹配、不做 NLP 语义理解——清单覆盖实证 run 的失败声明形态。匹配窗口
    收敛到开头 ``_MARKER_DECLARATION_WINDOW`` 字符的失败声明区：假成功
    抓取语义保持（开头即声明失败仍判 failed），摘要中段的功能词复述
    （成功摘要的叙事性提及）不降级。
    """
    head = text[:_MARKER_DECLARATION_WINDOW]
    for pat in _BUSINESS_FAIL_PATTERNS:
        if pat in head:
            return pat
    return None


def _signal_evidence(lines: list) -> Optional[str]:
    """事件序列中是否含 budget-exhausted / spec-missing 类结构性信号。

    返回首个命中信号词汇（``_BUSINESS_FAIL_SIGNALS``）作为凭据摘要；
    未命中返回 None。判定只读 run 产物事件行（D2），不接运行时对象。
    """
    for line in lines:
        if not isinstance(line, dict):
            continue
        text = json.dumps(line, ensure_ascii=False)
        for sig in _BUSINESS_FAIL_SIGNALS:
            if sig in text:
                return f"signal={sig}"
    return None


# 终态邻近窗口（行数）：run 产物收尾恒为尾三行 [assistant, run_metrics,
# result] 结构（runner 收尾先落 run_metrics 指标行再落 result 终态行，其前
# 是最后一条 assistant 事件）。窗口内的 assistant 行承载与 result 终态摘要
# 同源的收工叙事（实测不逐字等于 result 全文），不再作信号证据源。
_TERMINAL_ADJACENT_WINDOW = 3

# 深扫行数上限（design D2）：窗口长尾 run 实测量级上界，超限多为异常残留转录；
# 与「仅离群 run 深扫」双闸限制自省自身开销。
MIDFLIGHT_SCAN_MAX_LINES = 20000


def _strip_terminal_echo_lines(lines: list) -> list:
    """剥除终态邻近窗口（尾三行结构）中的 assistant 收工叙事回声行。

    evo-fix-self-review-phantom-failed-samples 1.1：result 文本正是窗口内
    assistant 消息的同源副本（收工叙事），正文失败词必然同时出现在回声行——
    不剥除则 marker 声明窗口收窄（698a9a0d）被信号路径原路绕过（2026-09-25
    两幻影误报实拍：impl/planner run 收工摘要正文提及「预算耗尽」即被判
    failed，重启 daemon 亦不可消除）。排除按行结构识别（窗口内 type=assistant
    即回声行）、不做逐字副本内容匹配；若调用方传入长于窗口的行序列，窗口
    外的 assistant 事件行（独立失败证据）原样保留——但当前唯一调用链
    _classify_run 只喂尾 3 行（_iter_window_classified_runs 固定
    _read_run_tail(p, 3)），窗口起点 max(0, len-3) 恒为 0，全部输入都落在
    窗口内，此保留分支实际不触发。
    """
    window_start = max(0, len(lines) - _TERMINAL_ADJACENT_WINDOW)
    kept = list(lines[:window_start])
    for line in lines[window_start:]:
        if isinstance(line, dict) and line.get("type") == "assistant":
            continue
        kept.append(line)
    return kept


def _iter_bounded_lines(path, max_lines: int, state: Optional[dict] = None):
    """有界流式行迭代器（三个 run 产物扫描器截断纪律的单点实现，
    code-review item cd5131fa9f97）。

    逐行 yield ``(行号, 原始行)``；超过 ``max_lines`` 行时置
    ``state["truncated"] = True`` 并停止（state 缺省新建，消费方可传入自身
    状态字典复用同一键）。打开/读失败（OSError）静默终止产出（零值扫描，
    不阻断其余 run——三扫描器既有降级契约）。json 解析、信号匹配与差异
    状态（error/stderr 计数、agent_type 捕获、子串命中）由消费方自维护，
    截断口径（上限常量与 truncated 标注语义）在此单点演进。
    """
    if state is None:
        state = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f, 1):
                if i > max_lines:
                    state["truncated"] = True  # 行数上限：截断标注后停止
                    return
                yield i, line
    except OSError:
        return  # 读取失败按空产出（零值扫描），不阻断其余 run


def _scan_run_signals(path: Path) -> Optional[str]:
    """有界流式扫描 run 产物找结构性失败信号（预算耗尽/spec 缺失类）。

    只做逐行子串匹配（不完整 JSON 解析），命中首个信号词即返回凭据摘要；
    未命中返回 None。仅用于失败样本的归因补充（collect_failed_run_samples）：
    _classify_run 已给 detail 时以其为准，detail 为空（如 error 终态缺省
    error 文本）时拼出 signal=<词>；MUST NOT 据此改写 _classify_run 给出的
    category——成功终态（result 未命中 marker/终态邻近 3 行无信号）由终态
    判定直接计为 succeeded，不再做主题词扫描降级（主题词与 repair/planner/
    evo 轮正文高度重合，扫描必然误报）。

    行数上限（code-review item 04ff4f4eb341）：与 _scan_run_midflight/
    _scan_run_stall_totals 同套 MIDFLIGHT_SCAN_MAX_LINES 纪律——daemon 巡检
    进程内对每个空 detail 失败 run 逐个重扫转录，单文件可 MB 级，无上限时
    IO/CPU 随失败 run 数×转录体积线性放大；超限截断并以 signal=truncated
    注记带出（保留 signal= 前缀，双源交叉守卫对截断未命中的样本照常可查
    daemon 侧终态），不冒充全量扫描。
    """
    state: dict = {}
    for _i, line in _iter_bounded_lines(path, MIDFLIGHT_SCAN_MAX_LINES, state):
        if not line.strip():
            continue
        for sig in _BUSINESS_FAIL_SIGNALS:
            if sig in line:
                return f"signal={sig}"
    if state.get("truncated"):
        # 行数上限：截断标注带出（超限归因以 truncated 注记留痕，不冒充全量扫描）
        return f"signal=truncated(>{MIDFLIGHT_SCAN_MAX_LINES}行)"
    return None


def _terminal_status_types() -> set:
    """终态词表单源（phantom-running-guard：core.dashboard.data.runs 的
    RUN_TERMINAL_STATUS_MAP 键集）。

    延迟导入对齐本模块风格（参照 _run_terminal_success，避免加载序副作用）；
    词表演进以该映射为单源，本侧 MUST NOT 复制定义第四套词表，MUST NOT
    消费 core.agent_runner.liveness.RUN_TERMINAL_EVENT_TYPES（该集合故意
    排除 superseded 防退避窗口双派发，语义为存活判定而非事后统计）。导入
    失败返回空集——分类退回原行为（result/error 之外的 type 一律 running），
    不因词表读取失败制造改判。
    """
    try:
        from core.dashboard.data.runs import RUN_TERMINAL_STATUS_MAP  # noqa: PLC0415

        return set(RUN_TERMINAL_STATUS_MAP)
    except Exception:
        return set()


def _classify_run(run_id: str, lines: Optional[list]) -> tuple:
    """按产物终态分类一条 run：返回 (category, detail)。

    category ∈ {succeeded, failed, instant_hang, timeout, dropped, running,
    superseded, ended}。
    - succeeded: 终态 result 且文本无业务失败标记/信号
    - failed:    业务失败（result 文本命中标记或事件序列含失败信号）或
                 终态 error 且非超时/秒挂
    - timeout:   终态 error 且文本含超时信号
    - instant_hang: 终态 error 且文本命中秒挂签名
    - dropped:   空文件 / 无任何事件（文件可读但确为空；IO 读失败不在此列，
                 见 running 的 read-error 形态）
    - superseded: 终态 superseded（弃置/重试件——同一逻辑 run 的中间弃置
                 分片，最终结果活在后续分片，不算 running 也不算成功）
    - ended:     其他已知终态（interrupted/cancelled/frozen-terminated/
                 gate-blocked 及词表未来新增者）——已终结但非成功交付
    - running:   有事件但末行非任何已知终态（真实在跑或异常残留；聚合侧
                 另有 stale 对账细分，见 _reconcile_running_run）。lines 为
                 None（_read_run_tail 产物读取 IO 异常，code-review item
                 447c5e2e1a26）也归此桶（detail=read-error），交由同一
                 stale 对账细分，不判 dropped 污染「丢弃/空」统计
    """
    if lines is None:
        # 产物读取 IO 异常（_read_run_tail 返回 None）：文件真实存在，判
        # dropped 会把读失败污染进「丢弃/空」桶；按 running 处理，对账
        # 通道与真实在跑一致。
        return "running", "read-error"
    if not lines:
        return "dropped", "empty"
    last = lines[-1]
    if not isinstance(last, dict):
        return "running", "no-terminal"
    t = last.get("type")
    if t == "result":
        # 业务失败语义（D1 双源交叉）：result 文本命中标记 → failed；未命中
        # 但终态邻近事件行有结构性失败信号（预算耗尽/spec 缺失）→ failed
        # （护栏）；否则 succeeded。
        marker = _business_fail_marker(str(last.get("result") or ""))
        if marker is not None:
            return "failed", f"marker={marker}"
        # 信号护栏只读终态邻近的事件行，并先剥除其中的 assistant 收工叙事
        # 回声行（_strip_terminal_echo_lines，窗口含 result 终态行；剥除后
        # 末行恒为 result 终态，[:-1] 再排除终态自身）：终态正文的失败声明
        # 归 marker 声明窗口管辖，正文中段的功能词复述（如成功摘要里的
        # 「预算耗尽发一次性 warning」）与回声行同现的失败词都不是结构性
        # 事件信号，不构成 marker 未命中后的二次降级依据（2026-09-24/25
        # 实拍误判两源）。接受项边界：结构性信号词仅出现在 result 终态行
        # （正文落在 100 字符 marker 窗口之外、或位于该行非 result 字段）
        # 或 assistant 回声行时已无检测路径——此类失败通常同时体现为
        # subtype!=success / is_error=True 或声明区 marker 命中，信号路径
        # 仅是兜底，此 fail-open 敞口为接受项（对 698a9a0d「兜底通道不收窄」
        # 决策的有意推翻；聚合侧另有双源交叉守卫兜住漏网，见
        # collect_failed_run_samples）。（本分类管线只消费尾 3 行：唯一调用
        # 链 _iter_window_classified_runs 固定 _read_run_tail(p, 3)，剥除窗
        # 口起点恒为 0，全部输入都落在终态邻近窗口内，窗口外不存在独立事件
        # 行；信号词在尾 3 行之外时不再翻转分类，见
        # _iter_window_classified_runs 的接受项边界说明。）
        signal = _signal_evidence(_strip_terminal_echo_lines(lines)[:-1])
        if signal is not None:
            return "failed", signal
        return "succeeded", ""
    if t != "error":
        # 终态词表对齐（phantom-running-guard D2）：result/error 之外的已知
        # 终态按词表分流——superseded 判弃置/重试件（原地重试弃置旧分片，
        # 最终结果活在后续分片），其余已知终态判 ended；词表新增终态无需改
        # 本侧即落 ended，不误计 running。result/error 分支的业务失败语义
        # 不在此列，逐字节保持。
        terminal_types = _terminal_status_types()
        if t in terminal_types:
            if t == "superseded":
                return "superseded", "superseded"
            return "ended", str(t)
        return "running", "no-terminal"
    text = str(last.get("error") or "")
    if "Timeout after" in text or "run timeout" in text:
        return "timeout", text[:140]
    if any(p in text for p in _INSTANT_FAIL_PATTERNS):
        return "instant_hang", text[:140]
    return "failed", text[:140]


def _collect_run_files(runs_dir: Path) -> list:
    """并集：当前目录 + 归档目录 *.jsonl，同 run_id 当前目录优先去重。

    归档目录不存在时退化为仅当前目录。返回按 run_id 去重后的 Path 列表
    （run_id = p.stem）。只读遍历，不触发任何写操作。

    dsh 伴随事件流排除（evo-add-self-review-dsh-events-dedup）：dsh 车道
    每个 run 同侧落 ``<run_id>.dsh-events.jsonl`` 取证旁路 dump（dsh_adapter
    写侧命名单源保证合法 run_id 不含该后缀），它是投影层取证产物、非 run
    产物——裸 glob 会把每个已完结 dsh run 的伴随流当独立 run 计数（虚增
    total），且其事件词表无终态类型、经 _reconcile_running_run 对账落入
    stale 桶（信号 100% 失真）。合并点统一按 liveness._is_dsh_events_dump
    判式过滤（该判式已被 liveness/run_files/dashboard runs 三处消费，本处
    第四处同源引用防名单漂移），两处 glob 一次覆盖；文件本体不动，仍可作
    后续深扫证据源。
    """
    try:
        # 延迟导入对齐本模块风格（避免加载序副作用；liveness 顶层拉入
        # harness/one_shot 链，不宜上提模块级）。
        from core.agent_runner.liveness import _is_dsh_events_dump  # noqa: PLC0415
    except Exception:  # pragma: no cover - 加载序异常回退同语义本地判式
        def _is_dsh_events_dump(run_file: Path) -> bool:
            return run_file.stem.endswith(".dsh-events")

    files: list = []
    try:
        files = list(runs_dir.glob("*.jsonl"))
    except OSError:
        pass
    arc = runs_dir / "archive"
    if arc.is_dir():
        try:
            current_stems = {f.stem for f in files}
            for p in arc.glob("*.jsonl"):
                if p.stem not in current_stems:
                    files.append(p)
        except OSError:
            pass
    # 合并点统一过滤：两处 glob 一次覆盖，伴随流不产伪 run_id
    return [f for f in files if not _is_dsh_events_dump(f)]


def _run_terminal_success(project_root, run_id: str) -> Optional[bool]:
    """查 daemon 侧 run_metrics 指标的 terminal 是否 success（双源交叉守卫读源）。

    数据源 = .fenix/logs/fenix-harness.log 的 run_metrics 结构化指标行（daemon 收尾
    写入，context 含 terminal；正常 result 收尾一律记 terminal="success"，与
    result 文本内容无关），读侧复用 core.dashboard.data.runs 的 metric 索引
    公共访问器（含 .fenix-harness.log.1 轮转回退与 attempt 后缀对齐）。延迟导入
    对齐本模块风格（避免加载序副作用）。索引查不到该 run 终态（日志轮转出窗/
    旧日志）返回 None——调用侧按「索引缺失维持现状」处理，宁可不拦不可误伤
    真实失败样本。
    """
    try:
        from core.dashboard.data.runs import load_run_metric  # noqa: PLC0415

        metric = load_run_metric(project_root, run_id)
    except Exception:
        return None
    if not isinstance(metric, dict):
        return None
    terminal = metric.get("terminal")
    if terminal is None:
        return None
    return str(terminal).strip().lower() == "success"


def _is_phantom_signal_failure(project_root, run_id: str, detail: str) -> bool:
    """双源交叉守卫（evo-fix-self-review-phantom-failed-samples 2.2/2.3 起建，
    evo-self-review-phantom-failure-dual-source-veto 1.1/1.2 扩界）：产物侧
    failed 归因 detail 落入幻影形态（三分支，形态锚定、不空泛匹配任意
    error 文本）而 daemon 侧 run_metrics 终态为 terminal=success（正常
    result 收尾即记 success，与 result 文本/收尾交换无关）→ 幻影失败，
    daemon 终态权威裁决。collect_runs_stats（计数侧改计 succeeded）与
    collect_failed_run_samples（样本侧排除并改写告警）共用本判定，守卫
    条件单点维护、计数与样本口径一致。三分支幻影形态：
    - signal= 前缀：结构化失败信号（首源 2026-09-25 两 run，result 文本
      回声）；
    - Exit code 前缀：error 终态 CLI 退出形态（第三源 evo-1792692791 实拍
      尾行 {"type":"error","error":"Exit code: 1","exit_code":1}，detail 由
      _classify_run error 分支的 error 文本前 140 字符截出；CLI 429 死于
      收尾交换、产物直读按成功落地即 terminal=success——MUST NOT 空泛匹配
      任意 error 文本，后续形态按实拍扩充）；
    - marker= 前缀：失败词复述（第二源 2026-10-22 三现；原「marker= 与
      error 终态 MUST NOT 纳入守卫」排除约定由本条「daemon 终态权威裁决」
      取代，本 SPEC 显式推翻该先例）。
    索引查不到该 run 终态时维持现状（False）计入，不因缺数据改判（宁可
    不拦不可误伤真实失败样本）。
    """
    if not (
        detail.startswith("signal=")
        or detail.startswith("Exit code")
        or detail.startswith("marker=")
    ):
        return False
    return _run_terminal_success(project_root, run_id) is True


def _record_phantom_failure_alert(store, logger, run_id: str, detail: str) -> None:
    """幻影失败告警（self_review_phantom_failure，warning、不自动 mark_handled）。

    守卫触发即意味着分类器仍有意料外误报：warning + 不 mark_handled 保证
    人工可见（聚合每日至多一轮，频度天然受控）。store 未注入时降级
    logger.warning（守卫排除照常生效，仅少一条 admin 告警留痕）。扩界后
    detail 覆盖 signal= / Exit code（error 终态）/ marker= 三类幻影形态
    （evo-self-review-phantom-failure-dual-source-veto 1.1/1.2），措辞按
    「产物侧归因 + daemon 终态裁决」泛化，不再锚定信号路径。
    """
    description = (
        f"自省分类疑幻影失败：run {run_id} 按产物侧归因（{detail}）判 "
        "failed，但 daemon 侧 run_metrics terminal=success（正常 result "
        "收尾，与产物失败归因分叉）——不计入失败统计，请人工核对分类器"
        "是否仍有漏网"
    )
    written = False
    if store is not None:
        try:
            from .admin_store import ESCALATION  # noqa: PLC0415

            rec = store.append(
                {
                    "kind": ESCALATION,
                    "signal_type": "self_review_phantom_failure",
                    "spec": None,
                    "severity": "warning",
                    "description": description,
                    "evidence": f"run_id={run_id} detail={detail} terminal=success",
                    "recommended_action": (
                        "核对 .fenix/runs 该 run 产物终态与 daemon 收尾链："
                        "signal= 命中收口 _BUSINESS_FAIL_SIGNALS 词表或 "
                        "_strip_terminal_echo_lines 窗口；marker= 失败词复述"
                        "收口 _business_fail_marker 声明窗口；Exit code 形态"
                        "核对 CLI 收尾交换/salvage 登记是否已按成功落地"
                        "（terminal=success）"
                    ),
                }
            )
            # code-review item b2cc66e886cb：append 被下限保护拒写时返回
            # None 且记录未落盘（admin_store.append 契约），按未落地处理
            # 回退 logger.warning 留痕，与写侧 _record_failure_alert 的
            # 防御口径对齐（守卫告警留痕不整体丢失）。
            written = rec is not None
        except Exception:
            written = False
    if not written and logger is not None:
        logger.warning("self_review", description)


def collect_runs_stats(
    project_root,
    window_start: datetime,
    pre_classified: Optional[List[tuple]] = None,
    window_end: Optional[datetime] = None,
) -> Dict[str, int]:
    """[window_start, window_end) 窗口（调度侧为 [last_run_at, now] 增量，
    首跑回退 24h）runs 统计（成功/失败/秒挂/超时/丢弃/在跑/弃置重试件/
    其他终态/无终态残留），排除 self-review run 自身。

    桶位（phantom-running-guard D3，counts 初始 dict 与 _classify_run 的
    category 枚举同步扩展，未知 category 落 counts 即 KeyError——这是本条
    最大回归点，测试锁定）：superseded=弃置/重试件（同一逻辑 run 的中间
    弃置分片，最终结果活在后续分片）；ended=其他已知终态（interrupted/
    cancelled/frozen-terminated/gate-blocked，已终结但非成功交付）；
    stale=无终态残留（D4 对账产物：末行非任何已知终态、产物 mtime 停更超
    RUN_STALE_SECONDS 且指标查无 success 终态）。running 在共享分类产出
    （_iter_window_classified_runs）内已完成 stale 对账细分，本函数不再
    改判——「在跑/无终态」因此收窄为真实在跑/近期无终态，不再被弃置件
    稀释。

    窗口 = [window_start, window_end)（归属判定左闭右开，见 _in_window），
    其中 window_end 为调用侧贯穿传入的
    冻结快照值（code-review item bf3b2bc56a05：调度侧一次冻结后全节共用，
    保证同一份日报各节窗口上界一致）；None 时函数入口冻结 now_utc() 兜底
    （直调兼容），聚合执行期间不再调用实时时钟判定窗口归属。窗口
    遍历、归窗、分类与双源守卫与 collect_failed_run_samples 消费同一份共享
    产出（_iter_window_classified_runs + _is_phantom_signal_failure，口径
    单点维护，code-review item 45181d22b901）。统计源为当前目录 + 归档目录
    并集（archive 目录不存在时忽略），同 run_id 当前目录优先去重。产物文件
    只读，不触发任何写操作。

    pre_classified（code-review item 8c9ee042a091）：调用侧已物化的
    _iter_window_classified_runs 分类产出（同轮自省一次分类、统计与样本
    两侧共享，消除重复的全量分类重扫）；传入时跳过窗口重扫，window_end
    亦不再参与。
    """
    counts = {
        "total": 0,
        "succeeded": 0,
        "failed": 0,
        "instant_hang": 0,
        "timeout": 0,
        "dropped": 0,
        "running": 0,
        # phantom-running-guard 1.2：新桶位预先入 dict，防 counts[category]
        # += 1 对新 category 抛 KeyError（本条最大回归点，测试锁定）
        "superseded": 0,
        "ended": 0,
        "stale": 0,
    }
    if pre_classified is not None:
        runs = pre_classified
    else:
        # 快照化：聚合启动时冻结窗口上界（调用侧贯穿传入时用调用侧快照）
        if window_end is None:
            window_end = now_utc()
        runs = _iter_window_classified_runs(project_root, window_start, window_end)
    for run_id, _p, _ts, category, detail in runs:
        # 判定口径（result-based classification）：succeeded 以 _classify_run 的
        # result 分支判定结果为准，不引入成功语义文本白名单（朴素文本如
        # 「已退出」同样计为 succeeded）。本函数无 detail 输出通道，MUST NOT
        # 追加 _scan_run_signals 改写 category——running/dropped/timeout/
        # instant_hang 桶位保持不变。
        # 双源交叉守卫（与样本侧共用 _is_phantom_signal_failure）：对幻影
        # 形态 detail（signal= / Exit code / marker= 前缀，daemon 终态权威
        # 裁决——evo-self-review-phantom-failure-dual-source-veto 1.1/1.2
        # 扩界，原「marker= 命中与 error 终态失败照常计入」锁定由本条取代）
        # 比对 daemon 侧 terminal，terminal=success 即幻影失败，改计
        # succeeded（不计失败统计）；其余形态失败与索引查不到该 run 终态时
        # 维持现状计入，不因缺数据改判（宁可不拦不可误伤）。
        if category == "failed" and _is_phantom_signal_failure(project_root, run_id, detail):
            category = "succeeded"
        counts["total"] += 1
        counts[category] += 1
    return counts


def collect_failed_run_samples(
    project_root,
    window_start: datetime,
    limit: int = 10,
    store=None,
    logger=None,
    pre_classified: Optional[List[tuple]] = None,
    window_end: Optional[datetime] = None,
) -> List[Dict[str, str]]:
    """收集 [window_start, window_end) 窗口内业务失败 run 样本（调度侧为
    [last_run_at, now] 增量，首跑回退 24h；run_id + 失败依据摘要），用于
    可追溯输出。

    返回 ``[{run_id, detail}]``：detail 为命中的业务失败标记（marker=...）或
    结构性失败信号（signal=...）摘要；仅分类为 failed 的 run 入选——
    phantom-running-guard 1.3/2.2 注释锁定：superseded（弃置/重试件）/ended
    （其他终态）/stale（无终态残留，D4 对账产物）等新桶位与 running/
    succeeded/dropped 同样不入选，失败样本口径以产物 marker/信号为归因源，
    不随新桶位扩展而分叉。
    窗口快照化（同 collect_runs_stats），按 _run_window_attr_ts 终态归属时刻
    判定归属（在飞/降级回退起点，evo-self-review-window-terminal-attribution
    1.2）；
    window_end 为调用侧贯穿传入的冻结快照值（code-review item
    bf3b2bc56a05），None 时函数入口冻结 now_utc() 兜底（直调兼容）。
    统计源与 collect_runs_stats 消费同一份共享产出（_iter_window_classified_runs：
    当前目录 + 归档目录并集，同 run_id 当前目录优先去重），保证计数与样本
    口径一致。

    pre_classified（code-review item 8c9ee042a091）：调用侧已物化的
    _iter_window_classified_runs 分类产出（同轮自省一次分类、统计与样本
    两侧共享，消除重复的全量分类重扫）；传入时跳过窗口重扫，window_end
    亦不再参与。

    双源交叉守卫（evo-fix-self-review-phantom-failed-samples 2.2 起建，
    evo-self-review-phantom-failure-dual-source-veto 1.1/1.2 扩界为 daemon
    终态权威裁决）：幻影形态样本（signal= / Exit code / marker= 前缀，见
    _is_phantom_signal_failure）查 daemon 侧 run_metrics 终态；
    terminal=success 则不计入失败样本，改写一条 self_review_phantom_failure
    告警（warning、不自动 mark_handled）。原「marker= 命中 MUST NOT 纳入
    守卫、照常计入失败」锁定由本条取代——marker= 失败词复述与 error 终态
    Exit code 形态同为幻影源（正常 result 收尾即记 terminal=success，与
    result 文本/收尾交换无关）。store/logger 为可选注入（SelfReviewScheduler
    经 collect_daily_summary 透传 self.store/self.logger）；store 未注入时
    仍排除幻影但跳过告警、降级 logger.warning。
    """
    samples: List[Dict[str, str]] = []
    ts_by_run: Dict[str, float] = {}
    if pre_classified is not None:
        runs = pre_classified
    else:
        # 快照化：聚合启动时冻结窗口上界（调用侧贯穿传入时用调用侧快照）
        if window_end is None:
            window_end = now_utc()
        runs = _iter_window_classified_runs(project_root, window_start, window_end)
    for run_id, p, ts, category, detail in runs:
        # 仅 category=="failed" 入选（现状保持，无代码分支新增）：
        # superseded/ended/stale/running/succeeded/dropped 天然不入失败样本
        # （phantom-running-guard 1.3/2.2，docstring 与本注释双重锁定）。
        # 判定口径（result-based classification）：succeeded 以 _classify_run 的
        # result 分支判定结果为准（不引入成功语义文本白名单），成功终态不入选
        # 失败样本；接受项边界：终态邻近 3 行之外的主题词不再翻转分类。
        # 信号扫描兜底仅保留给 failed 样本的归因补充：_classify_run 已给 detail
        # 时以其为准，detail 为空（如 error 终态缺省 error 文本）时用有界信号
        # 扫描（≤MIDFLIGHT_SCAN_MAX_LINES 行，超限以 signal=truncated 注记带出）
        # 拼出 signal=<词> 摘要；MUST NOT 改写 _classify_run 给出的 category
        # （running/dropped/timeout/instant_hang 桶位不变，在飞 run 转录正文
        # 必含被修改源码字面量，改写会制造与本次修复同源的新误报）。
        if category == "failed" and not detail:
            sig = _scan_run_signals(p)
            if sig:
                detail = sig
        if category == "failed" and detail:
            # 双源交叉守卫（与计数侧共用 _is_phantom_signal_failure）：
            # terminal=success 而幻影形态（signal= / Exit code / marker=，
            # daemon 终态权威裁决）判 failed → 幻影失败，不计入失败样本、
            # 改写 phantom 告警（不自动 handled）；其余形态与索引查不到该
            # run 终态时维持现状计入，不因缺数据改判。
            if _is_phantom_signal_failure(project_root, run_id, detail):
                _record_phantom_failure_alert(store, logger, run_id, detail)
                continue
            samples.append({"run_id": run_id, "detail": detail})
            ts_by_run[run_id] = ts
    # 按窗口归属时间戳排序（最新 run 排前；口径同 collect_runs_stats：
    # 终态归属时刻优先，在飞/降级回退起点或 mtime），同 ts 以 run_id 字典序
    # 决胜保证确定性——run_id 纯字典序在跨 agent 类型前缀时与时间序不一致；
    # limit 截断
    samples.sort(key=lambda s: (ts_by_run[s["run_id"]], s["run_id"]), reverse=True)
    return samples[:limit]


# ── 中途信号采集（add-self-review-midflight-signals）────────────────────
# 第六数据源：窗口内全部车道 run（含终态成功者）的中途浪费/险情机械化信号。
# 扫描策略 = run_metrics 量化初筛（零事件流读取）+ 离群 run 事件流深扫 +
# 编排层救回痕迹归集。只进自省摘要，不新增 admin 告警（降噪铁律）。

# 初筛离群倍数（design D1）：run 指标 > 同 agent_type 组基线 × 3 即离群
# （成功与失败 run 同口径；基线默认组中位，批量车道 turns 维为近期批分布
# P90，见 MIDFLIGHT_BATCH_BASELINE_LANES）。×3 与 LATENCY_STALL_SECONDS 同为
# 保守倍数，宁漏勿噪；固定绝对阈值被否——阈值随模型/车道配置漂移失效。
# 实测偏松/偏紧调此常量。
MIDFLIGHT_OUTLIER_MULTIPLIER = 3

# 初筛最小组样本数（design D1）：组内某维度有效样本 < 3 时该维度跳过（2 个
# 样本互为彼此的离群对照无意义；全组 0/缺失时有效样本数自然 < 3 一并跳过）。
MIDFLIGHT_MIN_GROUP_SAMPLES = 3

# 初筛维度（proposal）：turns / cost_usd / duration_seconds 三维度。
MIDFLIGHT_OUTLIER_DIMS = ("turns", "cost_usd", "duration_seconds")

# 批量相关车道（evo-add-run-metrics-lane-baseline 方案 3）：这些车道的 turns
# 规模由批大小（fix 批条目数 / 审查 manifest 文件数）驱动，窗口中位基线会把
# 「正常长批」误判离群——2026-10-08 窗口实测 code-fix 组 12/12 全误报（组内
# 中位 49×3=147 < 正常批 158）。仅对 turns 维改用组内近期批分布 P90 基线
# （cost/duration 与批大小弱相关，维持窗口中位）；实测偏松/偏紧调此清单。
MIDFLIGHT_BATCH_BASELINE_LANES = ("code-fix", "code-review")

# 近期批分布基线窗口（evo-add-run-metrics-lane-baseline 方案 3）：基线取同
# 车道窗口内最近 N 个有效批（不含当前 run、排除重试轮，按时间倒序）。
MIDFLIGHT_BASELINE_RECENT_BATCHES = 10

# 摊薄维度（evo-refine-midflight-outlier-dims 1.1）：批量车道这两维按台账
# 条目数摊薄对比（run 值与组基线统一换算为单位条目值再过 3 倍判定），
# 消除批量 run 的绝对倍数误报——2026-10-17 窗 code-fix 修 9 条 cost 3.401
# 对单条目组中位 0.483 标 7.05 倍、duration 521s 标 3.5 倍，摊薄后
# 0.378/条 vs 0.483/条、57.9s/条 vs 146.9s/条（与基线批仅差 15-18%）不标。
# turns 维已有近期批 P90 车道基线，本提案不动。
MIDFLIGHT_DILUTED_DIMS = ("cost_usd", "duration_seconds")

# 纯文本轮占比维度（evo-refine-midflight-outlier-dims 1.2）：双条件阈值判定
# ——turns 超绝对轮数阈值「且」text_turns/turns 超占比阈值才标离群。绝对
# 轮数条件挡小 run 高占比噪音（4 轮中 3 轮纯文本不标）；占比条件让无 API
# 停滞的轮次通胀可观测（2026-10-17 窗 turns=204 中 125 轮无 tool_use 纯文本
# 轮、latency_stalls=0，cost/时长/停滞三维度均不捕获）。实测偏松/偏紧调此
# 两常量（阈值与 MIDFLIGHT_OUTLIER_* 同处收口）。
MIDFLIGHT_TEXT_TURNS_MIN_TURNS = 100
MIDFLIGHT_TEXT_TURNS_RATIO_THRESHOLD = 0.5

# 取数坑注记（evo-refine-midflight-outlier-dims 1.2）：纯文本轮占比两值
# MUST 取自 run 产物文件的 context metrics 行原始行值（text_turns 与 turns
# 同一条行），MUST NOT 取 core/dashboard/data/runs.py 索引合并值——索引按
# run_id 合并、同名字段后行胜出（runs.py :96-104），dsh run 收尾连写多条
# run_metrics 形态行时终态行的 turns 会覆盖 context 行值而 text_turns 无
# 同名键不被覆盖，混合行比值失真（初筛读日志/归档行而非 dashboard 索引）。

# 重试轮 run_id 后缀（evo-add-run-metrics-lane-baseline 方案 3）：与
# core/dashboard/data/runs.py _strip_run_attempt_suffix 同口径——-a<n>
# attempt / -r<n> 原地重试，可叠加（<base>-a1-r1）。无后缀不可辨时不排除、
# 保守入基线。
_MIDFLIGHT_RETRY_SUFFIX_RE = re.compile(r"(?:-[ra]\d+)+$")


def _is_retry_run(run_id: str) -> bool:
    """重试/attempt 轮辨识：run_id 以 -r<n>/-a<n>（可叠加）结尾。

    run_id 内嵌开始时间戳（-<unix秒>）不命中（数字前无 r/a），spec 名以
    -a2/-r3 结尾属极边界（与 _RUN_TS_RE 同族限制，接受项）。
    """
    return bool(_MIDFLIGHT_RETRY_SUFFIX_RE.search(run_id))


def _recent_batch_p90(values: List[float]) -> float:
    """最近秩 P90：升序第 ⌈0.9·n⌉ 个（1 基，下标 ⌈0.9·n⌉-1）。

    不用 statistics.quantiles（插值法小样本外推出界、基线可超最大样本），
    最近秩基线恒 ≤ 最大样本，「近 N 批第 9 大」解释直白可复核。
    """
    ordered = sorted(values)
    idx = max(0, -(-len(ordered) * 9 // 10) - 1)
    return float(ordered[idx])

# 中途 error/stderr 事件首条摘要截断长度（tasks 2.1）。
_MIDFLIGHT_EVENT_SUMMARY_MAX = 140

# 救回痕迹样本上限与 message 截断（tasks 3.1：每组至多 5 条样本）。
_RESCUE_TRACE_SAMPLE_MAX = 5
_RESCUE_TRACE_SAMPLE_MSG_MAX = 200

# 救回痕迹「关键词 → 组件」成对模式（design D3 / tasks 3.1，文案取自
# 2026-09-25 实测日志取证）。关键词与组件 MUST 成对绑定：泛词 retry 单独成
# 模式会卷入 event_bus 大量无关行（实测 1156 条）。
# 来源日志语句（单点维护，文案变更时改这里 + 此清单）：
# - "provider switched …" → agent_runner（runner.py 换道打点 warning 行，
#   如 "provider switched inferaiapi.com → corealgos.com for '<spec>'"）
# - "… — in-place retry …" → agent_runner（transient 退避续跑 / Artifact
#   gate 续跑 warning 行）
# - "(gave up: …)" → pm_engine（派发收尾 error 行嵌入 AgentRunResult.error，
#   如 "Failed to create worktree (gave up: parallel run or manual freeze)"）
# 实测零命中、暂不作主模式的兜底候选（注释留证，文案出现时再启用）：
# "do_continue" / "no longer exists" / "fresh create"。
_RESCUE_TRACE_PATTERNS = (
    {"keyword": "provider switched", "component": "agent_runner"},
    {"keyword": "in-place retry", "component": "agent_runner"},
    {"keyword": "gave up", "component": "pm_engine"},
)


def _iter_window_runs_rows(project_root, window_start: datetime, window_end: datetime):
    """窗口遍历的尾行物化形态：yield (run_id, 产物 Path, 归属时间戳, 尾读行)。

    code-review item a6e1ff61b92f：归窗（_run_window_attr_ts 的 run_metrics
    duration 尾读）与分类（_classify_run 的同参数尾读）消费同一份物化行，
    单趟遍历每 run 只读一次（原形态每 run 归窗+分类各读一遍，IO 随窗口
    run 数线性翻倍）。行在归窗前读取，尾行不可读（None）按缺样降级语义
    与原先两次独立读取一致。
    """
    runs_dir = Path(project_root) / ".fenix" / "runs"
    if not runs_dir.is_dir():
        return
    for p in _collect_run_files(runs_dir):
        run_id = p.stem
        if run_id.startswith("review-"):
            continue  # 自省 run 不审视自身
        try:
            stat = p.stat()
        except OSError:
            continue
        rows = _read_run_tail(p, _TERMINAL_ADJACENT_WINDOW)
        ts = _run_window_attr_ts(run_id, p, int(stat.st_mtime), tail_rows=rows)
        if ts is not None and _in_window(from_epoch(ts), window_start, window_end):
            yield run_id, p, ts, rows


def _iter_window_runs(project_root, window_start: datetime, window_end: datetime):
    """产出窗口内 (run_id, 产物 Path, 归属时间戳)：当前目录 ∪ 归档并集，排除
    review- 前缀。

    口径同 collect_runs_stats：_collect_run_files 并集去重（同 run_id 当前目录
    优先），归属键走 _run_window_attr_ts（终态事件时刻优先：run_id 内嵌起点
    + 档案 run_metrics duration_s；降级回退起点/mtime，evo-self-review-window-
    terminal-attribution 1.2）。只读遍历。三元组形态适配不需尾行明细的
    消费者（_collect_metrics_outliers 等）；归窗+分类共用单趟读取走
    _iter_window_runs_rows（item a6e1ff61b92f）。
    """
    for run_id, p, ts, _rows in _iter_window_runs_rows(
        project_root, window_start, window_end
    ):
        yield run_id, p, ts


def _reconcile_running_run(project_root, run_id: str, p: Path, window_end: datetime) -> tuple:
    """残余 running 判定的双源对账（phantom-running-guard D4，宁可不拦不可误伤）。

    对 _classify_run 判 running（末行非任何已知终态）的 run 细分；仅 running
    判定触发（终态 run 零额外 IO），mtime 以统计时刻（window_end 快照）为基准：
    - 产物 mtime 距 window_end 超 RUN_STALE_SECONDS（core.dashboard.data.runs
      单源，dashboard 读侧同款判据；延迟导入对齐本模块风格）且
      _run_terminal_success（含 attempt 后缀对齐）未返回 True（None=指标索引
      查无；False=查得非 success 终态，run_metrics terminal 值域含 failure/
      frozen/cancelled/circuit）→ stale（无终态残留）。非 success 终态 MUST
      NOT 按成功提升、MUST NOT 改计 failed——失败样本归因以产物 marker/信号
      为源，指标侧无归因 detail，强行改计会造成 counts 与失败样本口径分叉。
    - 查得 terminal=success → succeeded（run 实际收尾、产物断尾——daemon
      崩溃截断收尾形态，指标已记终态）。
    - mtime 新鲜（真实在跑或近瞬状态）或数据缺失（stat 失败/阈值单源导入
      失败）→ 维持 running 不改判。
    """
    try:
        from core.dashboard.data.runs import RUN_STALE_SECONDS  # noqa: PLC0415
    except Exception:
        return "running", "no-terminal"
    try:
        age_seconds = window_end.timestamp() - p.stat().st_mtime
    except OSError:
        return "running", "no-terminal"
    if age_seconds <= RUN_STALE_SECONDS:
        return "running", "no-terminal"
    if _run_terminal_success(project_root, run_id) is True:
        return "succeeded", "terminal=success"
    return "stale", "no-terminal"


def _iter_window_classified_runs(project_root, window_start: datetime, window_end: datetime):
    """窗口内 run 的分类产出，collect_runs_stats 与 collect_failed_run_samples
    共用的单一口径源（code-review item 45181d22b901）：yield (run_id, 产物
    Path, 归属时间戳, category, detail)。

    遍历与归窗复用 _iter_window_runs；(category, detail) = _classify_run 读
    尾 3 行。判定口径（result-based classification）两侧同源：succeeded 以
    _classify_run 的 result 分支判定为准——result 文本未命中 _business_fail_marker
    且终态邻近事件行（尾 3 行中剥除 result 终态正文及其 assistant 回声行后）
    未命中 _signal_evidence 即计为 succeeded，不引入成功语义文本白名单；
    接受项边界：信号词位于终态邻近 3 行之外时不再翻转分类（原先由全文件
    扫描捕获）；实证上盲派空 spec run 的失败凭据是 result 文本命中 marker
    （marker 路径保留），不依赖全文件扫描。

    残余无终态的 stale 对账（phantom-running-guard 2.1）下沉本单点：仅
    _classify_run 判 running 的 run 追加双源对账（_reconcile_running_run），
    统计与失败样本两侧消费同一份产出，口径天然一致（pre_classified 直调
    路径消费的即对账后产出；直调时 window_end 为 None 的兜底冻结沿用调用
    侧既有约定——物化点冻结后贯穿，本函数入参恒为具体快照值）。

    双源交叉守卫不在此收口：collect_failed_run_samples 在分类后、守卫前还有
    一次 failed 空 detail 的有界信号回填（_scan_run_signals），守卫判定须按
    各自回填后的 detail 执行（_is_phantom_signal_failure）——若守卫前先行回填，
    collect_runs_stats 对「error 终态空文本」run 的既有计数会被改写。
    """
    for run_id, p, ts, rows in _iter_window_runs_rows(
        project_root, window_start, window_end
    ):
        # 尾读行数与 _strip_terminal_echo_lines 的剥除窗口共用同一单源常量
        # （code-review item e05105d6fbeb）：调窗只改一处，分类输入与剥除
        # 窗口不失配。分类直接消费归窗已物化的同一份尾行（item
        # a6e1ff61b92f），不再按相同参数二次读取。
        category, detail = _classify_run(run_id, rows)
        if category == "running":
            # 对账仅触达 running 判定的 run（终态 run 零额外 IO）
            category, detail = _reconcile_running_run(project_root, run_id, p, window_end)
        yield run_id, p, ts, category, detail


def _metrics_outlier_dims(metric: dict) -> dict:
    """单 run 指标的初筛维度值：仅保留数值型（非 bool）且 > 0 的维度。

    cost_usd 部分 provider 不回传（None）、未收尾 run duration 可能为 0——
    0/缺失不能作为离群候选（永不超过中位 ×3），也不计入组有效样本。
    """
    values = {}
    for dim in MIDFLIGHT_OUTLIER_DIMS:
        v = metric.get(dim)
        if _numeric_dim(v) and v > 0:
            values[dim] = v
    return values


def _numeric_dim(v) -> bool:
    """初筛维度数值型判定（非 bool 的 int/float），_metrics_outlier_dims 与
    纯文本轮占比取数共用同一口径。"""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _run_task_entry_count(project_root, metric: dict) -> Optional[int]:
    """run 关联的台账条目数（evo-refine-midflight-outlier-dims 1.1）。

    来源钉定为指标行 spec 字段经 core.run_task_track.parse_tasks_md 取
    len(all)（台账总条目，与 code_fix chain rollup 的台账口径一致）；spec
    缺失/解析失败/条目数为 0 → None（条目数不可得，参与摊薄可用性判定）。
    解析异常按不可得降级，不抛（观测字段不阻断初筛）。
    """
    spec = str(metric.get("spec") or "").strip()
    if not spec:
        return None
    try:
        from core.run_task_track import parse_tasks_md  # noqa: PLC0415

        all_ids, _checked = parse_tasks_md(project_root, spec)
    except Exception:
        return None
    try:
        n = len(all_ids or [])
    except TypeError:
        return None
    return n if n > 0 else None


# context metrics 行取数的产物文件尾读窗口（evo-refine-midflight-outlier-dims
# 1.2）：context metrics 行由 _run_agent 收尾 finally 落盘、必在文件末尾数行
# 内（其后至多再有 usage_missing warning/error 终态行）；尾读有界，避免为
# 每个窗口 run 全量扫描数十 MB 转录（assistant 事件单行可达数百 KB）。行被
# 窗口截断时 json 解析失败自然跳过（缺样不入组，fail-open）。
_CONTEXT_METRICS_TAIL_BYTES = 512 * 1024


def _read_context_metrics_row(path) -> Optional[dict]:
    """读 run 产物文件中最后一条含数值 text_turns+turns 的 context metrics
    转录行（type=run_metrics，_run_agent 收尾 finally 落盘）。

    取数坑（1.2 常量区注记）：MUST 读产物原始行而非 dashboard 索引合并值
    ——索引同名字段后行胜出，终态行 turns 覆盖 context 行值而 text_turns
    不被覆盖，混合行比值失真。两字段须同一条行且均为数值（非 bool），任一
    缺失（dsh 通道/历史行无 text_turns）→ None，该 run 该维跳过（缺样不入
    组，与 _metrics_outlier_dims 数值>0 过滤同口径）。文件缺失/不可读 →
    None，不抛（观测维度不阻断初筛）。
    """
    try:
        with open(path, "rb") as fh:
            try:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
            except OSError:
                return None
            start = max(0, size - _CONTEXT_METRICS_TAIL_BYTES)
            fh.seek(start)
            blob = fh.read()
    except OSError:
        return None
    found: Optional[dict] = None
    for raw_line in blob.split(b"\n"):
        line = raw_line.strip()
        if not line or b'"run_metrics"' not in line:
            continue
        try:
            row = json.loads(line.decode("utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(row, dict) or row.get("type") != "run_metrics":
            continue
        t = row.get("text_turns")
        n = row.get("turns")
        if _numeric_dim(t) and _numeric_dim(n):
            found = row  # 同一条 context 行原始值（末条胜出，收尾 finally 恒一条）
    return found


def _text_turn_ratio_outlier(ctx_row: Optional[dict]) -> Optional[Dict[str, Any]]:
    """纯文本轮占比维度判定（evo-refine-midflight-outlier-dims 1.2）。

    双条件：turns > MIDFLIGHT_TEXT_TURNS_MIN_TURNS 且 text_turns/turns >
    MIDFLIGHT_TEXT_TURNS_RATIO_THRESHOLD 才标（绝对轮数条件挡小 run 高占比
    噪音）。ctx_row 为 None（行缺失/字段缺失/类型不符）→ None 跳过。
    """
    if not isinstance(ctx_row, dict):
        return None
    n = ctx_row.get("turns")
    t = ctx_row.get("text_turns")
    if not (_numeric_dim(n) and _numeric_dim(t)) or n <= 0:
        return None
    # 脏值防护（JSON Infinity 往返 + 超大整数字面量）：非有限 float 跳过该维
    # （int(t)/int(n) 会抛 OverflowError）；超大 int 的 float 除法亦可能
    # OverflowError——兜 None 跳过，不让单条脏行降级整节初筛。
    if isinstance(t, float) and not math.isfinite(t):
        return None
    if isinstance(n, float) and not math.isfinite(n):
        return None
    try:
        ratio = t / n
    except OverflowError:
        return None
    if (
        n > MIDFLIGHT_TEXT_TURNS_MIN_TURNS
        and math.isfinite(ratio)
        and ratio > MIDFLIGHT_TEXT_TURNS_RATIO_THRESHOLD
    ):
        return {
            # value 承载占比（0-1），计数形态由渲染侧以 text_turn_count/
            # turns_count 呈现；median 承载占比阈值（kind=纯文本轮占比阈值）。
            "value": ratio,
            "median": MIDFLIGHT_TEXT_TURNS_RATIO_THRESHOLD,
            "baseline_kind": "text_turn_ratio",
            "text_turn_count": int(t),
            "turns_count": int(n),
        }
    return None


def _collect_metrics_outliers(
    project_root, window_start: datetime, window_end: Optional[datetime] = None
) -> List[Dict[str, Any]]:
    """量化初筛：窗口内 run_metrics 离群 run（design D1，零事件流读取）。

    经 core.dashboard.data.runs 公共访问器（延迟导入，对齐 _run_terminal_success
    先例）按 run 查 run_metrics 指标（进程内索引缓存，仅首查扫日志）；按
    agent_type 分组对 turns/cost_usd/duration_seconds 三维度做「组基线 ×
    MIDFLIGHT_OUTLIER_MULTIPLIER」离群判定，成功与失败 run 同口径。组内某维度
    有效样本 < MIDFLIGHT_MIN_GROUP_SAMPLES（含全组 0/缺失）时该维度跳过。

    分组键兜底（evo-add-run-metrics-lane-baseline 1.1）：指标行缺 agent_type
    （maintenance 三车道与 context metrics 兜底行的历史形态）时以 run_id 前缀
    经 infer_run_agent_type 推断车道归属，不再落入 unknown 混合组（混合组中位
    把 code-fix 正常长批全员误判离群——2026-10-08 窗口实测 12/12 全误报）。

    批量车道 turns 基线（同 spec 方案 3）：批量相关车道
    （MIDFLIGHT_BATCH_BASELINE_LANES）的 turns 基线改用组内近期批分布 P90
    （最近 N=MIDFLIGHT_BASELINE_RECENT_BATCHES 个有效批，不含当前 run、排除
    重试轮）；有效批样本 < MIDFLIGHT_MIN_GROUP_SAMPLES 回退窗口中位。其余
    维度与其余车道维持窗口中位。

    批量车道摊薄口径（evo-refine-midflight-outlier-dims 1.1）：批量车道的
    cost_usd/duration_seconds 维（MIDFLIGHT_DILUTED_DIMS）按台账条目数摊薄
    对比——run 值与组基线统一换算为单位条目值（条目数=_run_task_entry_count）
    后再过 3 倍判定，消除批量 run 的绝对倍数误报。回退约定为整维级：组内该
    维全部有效样本均可得条目数（>0）才启用摊薄，任一 run 缺失（spec 缺失/
    解析失败/条目数为 0）则该维整体回退现状绝对口径——单一基线，不把摊薄值
    与绝对值混进同一次中位计算。turns 维不摊薄（已有 P90 车道基线）。

    纯文本轮占比维度（同 spec 1.2）：绝对阈值双条件（turns 超阈值且
    text_turns/turns 超占比阈值），独立于组中位基线，数据源为 run 产物文件
    的 context metrics 转录行原始行值（_read_context_metrics_row）；行缺
    text_turns 字段该 run 该维跳过。

    Args:
        window_end: 窗口上界；调用侧（collect_daily_summary）传入口冻结快照，
            对齐 collect_runs_stats 快照化契约。None 时入口冻结兜底（直调兼容）。

    Returns: [{run_id, path, agent_type, terminal[, model], outliers: {维度:
        {value, median[, baseline_kind][, raw_value, raw_median, task_count][,
        text_turn_count, turns_count]}}}]；path 为事件流文件路径
        （_collect_run_files 并集），供深扫环节复用。median 为该 run 实际参与
        判定的组基线（批量车道 turns 维为 P90；批量车道摊薄维为单位条目值
        中位，baseline_kind=per_task_median，附 raw_value/raw_median/task_count
        供摊薄前后对账），缺省即组中位。text_turns 维 entry 为占比判定（
        baseline_kind=text_turn_ratio，附计数）。model 有值时附带（2.2，供
        轮次通胀与模型版本对照）。渲染侧既有键名 value/median 不变。索引查
        不到的 run（旧日志轮转出窗）跳过初筛，不视为离群也不报错；索引访问
        异常同样按缺失跳过。
    """
    if window_end is None:
        window_end = now_utc()  # 快照化兜底：直调时入口冻结
    try:
        from core.dashboard.data.runs import load_run_metric  # noqa: PLC0415
    except Exception:
        return []
    try:
        from core.agent_runner.run_files import infer_run_agent_type  # noqa: PLC0415
    except Exception:  # 前缀表不可用：退回 unknown 混合组（初筛不失明）
        infer_run_agent_type = None

    grouped: Dict[str, list] = {}
    for run_id, path, ts in _iter_window_runs(project_root, window_start, window_end):
        try:
            metric = load_run_metric(project_root, run_id)
        except Exception:
            continue  # 索引异常按缺失跳过，不报错
        if not isinstance(metric, dict):
            continue
        agent_type = str(metric.get("agent_type") or "").strip()
        if not agent_type:
            agent_type = (
                infer_run_agent_type(run_id)[0]
                if infer_run_agent_type is not None
                else "unknown"
            )
        grouped.setdefault(agent_type, []).append((run_id, path, ts, metric))

    outliers: List[Dict[str, Any]] = []
    for agent_type, runs in grouped.items():
        medians: Dict[str, float] = {}
        # 摊薄口径登记（1.1）：dim → {run_id: 条目数}；raw_medians 为同组
        # 绝对口径中位（摘要行摊薄前后对账用）。
        diluted_counts: Dict[str, Dict[str, int]] = {}
        raw_medians: Dict[str, float] = {}
        batch_lane = agent_type in MIDFLIGHT_BATCH_BASELINE_LANES
        # 台账条目数逐 run 记忆化（1.1）：同组 cost/duration 两摊薄维共用，
        # parse_tasks_md 不重读；仅摊薄可用性判定触达的 run 才解析。
        task_counts: Dict[str, Optional[int]] = {}
        # 维度解析逐 run 记忆化（code-review item aaf319e81f42）：同一 run
        # 的维度值被维度样本构建 / 近期批基线收集 / 逐 run 判定三处消费，
        # _metrics_outlier_dims 纯函数预计算一次共享缓存（run_id 经
        # _collect_run_files 并集去重唯一，可作键），判定行为不变，后续
        # 新增维度单点改。
        dims_by_run: Dict[str, dict] = {
            rid: _metrics_outlier_dims(m) for rid, _p, _ts, m in runs
        }
        for dim in MIDFLIGHT_OUTLIER_DIMS:
            samples = [
                (rid, m, dims_by_run[rid])
                for rid, _, _, m in runs
                if dim in dims_by_run[rid]
            ]
            if len(samples) < MIDFLIGHT_MIN_GROUP_SAMPLES:
                continue
            raw_values = [d[dim] for _rid, _m, d in samples]
            # 批量车道摊薄维（1.1）：组内该维全部有效样本均可得条目数才启用
            # 摊薄；任一缺失整维回退绝对口径（继续走下方绝对中位）。
            if batch_lane and dim in MIDFLIGHT_DILUTED_DIMS:
                counts: Dict[str, int] = {}
                dilutable = True
                for rid, m, _d in samples:
                    if rid not in task_counts:
                        task_counts[rid] = _run_task_entry_count(project_root, m)
                    c = task_counts[rid]
                    if not c:
                        dilutable = False
                        break
                    counts[rid] = c
                if dilutable:
                    diluted_values = [d[dim] / counts[rid] for rid, _m, d in samples]
                    medians[dim] = statistics.median(diluted_values)
                    raw_medians[dim] = statistics.median(raw_values)
                    diluted_counts[dim] = counts
                    continue
            medians[dim] = statistics.median(raw_values)
        # 近期批分布样本（批量车道 turns 基线，同 spec 方案 3）：排除重试轮
        # （重试轮 turns 被前序半成品抬高，入基线会抬高 P90 放跑真离群），
        # 按时间倒序排列；逐 run 取基线时再排除当前 run 自身并截取最近 N 个
        # （「最近 N=10 个有效批（不含当前 run）」）。
        recent_batches: list = []
        if batch_lane:
            for rid, _p, rts, m in sorted(runs, key=lambda r: r[2], reverse=True):
                if _is_retry_run(rid):
                    continue
                d = dims_by_run[rid]
                if "turns" in d:
                    recent_batches.append((rid, d["turns"]))
        for run_id, path, _ts, metric in runs:
            dims = dims_by_run[run_id]
            hit: Dict[str, Dict[str, Any]] = {}
            for dim, v in dims.items():
                if dim not in medians:
                    continue
                baseline = medians[dim]
                kind = "median"
                compare = v
                entry_count = task_counts.get(run_id)
                if dim in diluted_counts and entry_count:
                    # 摊薄维判定（1.1）：run 值换算为单位条目值再比（基线
                    # 已是单位条目值中位）。被判定 run 必为该维有效样本、
                    # 计入 diluted_counts 样本集，entry_count 缺失仅在该 run
                    # 非样本时出现（防御性回退绝对口径）。
                    compare = v / entry_count
                    kind = "per_task_median"
                if batch_lane and dim == "turns":
                    peers = [
                        val
                        for rid, val in recent_batches
                        if rid != run_id
                    ][:MIDFLIGHT_BASELINE_RECENT_BATCHES]
                    if len(peers) >= MIDFLIGHT_MIN_GROUP_SAMPLES:
                        baseline = _recent_batch_p90(peers)
                        kind = "p90_recent_batches"
                if compare > baseline * MIDFLIGHT_OUTLIER_MULTIPLIER:
                    # baseline_kind 仅在基线口径非组中位（批量车道 turns P90/
                    # 批量车道摊薄维）时附加：缺省即组中位，与既有行形态/
                    # 既有断言兼容。摊薄行附 raw_value/raw_median/task_count
                    # （摘要行摊薄前后两对数字，人工对账用）。
                    entry: Dict[str, Any] = {"value": compare, "median": baseline}
                    if kind == "per_task_median":
                        entry["baseline_kind"] = kind
                        entry["raw_value"] = v
                        entry["raw_median"] = raw_medians[dim]
                        entry["task_count"] = entry_count
                    elif kind != "median":
                        entry["baseline_kind"] = kind
                    hit[dim] = entry
            # 纯文本轮占比维度（1.2）：绝对阈值双条件，独立于组中位基线；
            # 数据源为产物文件 context metrics 转录行原始行值（同一条行），
            # 行缺 text_turns 字段该 run 该维跳过（缺样不入组）。
            ratio_entry = _text_turn_ratio_outlier(_read_context_metrics_row(path))
            if ratio_entry:
                hit["text_turns"] = ratio_entry
            if hit:
                outlier_rec: Dict[str, Any] = {
                    "run_id": run_id,
                    "path": str(path),
                    "agent_type": agent_type,
                    "terminal": metric.get("terminal"),
                    "outliers": hit,
                }
                # model（2.2）：有值才附键（既有行形态零变化），供轮次通胀
                # 与模型版本对照；取指标行原值原样记录不归一。
                model_v = metric.get("model")
                if isinstance(model_v, str) and model_v.strip():
                    outlier_rec["model"] = model_v.strip()
                outliers.append(outlier_rec)
    # 确定性输出：(agent_type, run_id) 字典序
    outliers.sort(key=lambda o: (o["agent_type"], o["run_id"]))
    return outliers


def _outlier_baseline_label(entry: dict) -> str:
    """初筛离群行基线标签（code-review item 845de9d2971b）：按 baseline_kind
    分支，与 _collect_metrics_outliers 的注记口径对齐——批量车道 turns 维为
    近期批 P90（p90_recent_batches）；批量车道摊薄维为单位条目值中位
    （per_task_median，evo-refine-midflight-outlier-dims 1.1）；纯文本轮占比
    维为阈值判定（text_turn_ratio，同 spec 1.2）；缺省即组中位。"""
    kind = entry.get("baseline_kind")
    if kind == "p90_recent_batches":
        return "近期批 P90"
    if kind == "per_task_median":
        return "摊薄组中位"
    if kind == "text_turn_ratio":
        return "纯文本轮占比阈值"
    return "组中位"


def _outlier_dim_text(dim: str, d: dict, success: bool) -> str:
    """单个离群维度的摘要行片段（evo-refine-midflight-outlier-dims 1.1/1.2）。

    摊薄行同时给摊薄前后两对数字（value/median 为单位条目值，raw_value/
    raw_median 为绝对口径原值，task_count 为摊薄分母）；纯文本轮占比行给
    计数形态与占比及双条件阈值；其余维度维持既有形态
    「dim=value（基线标签 median…）」。
    """
    success_note = "，成功收尾" if success else ""
    kind = d.get("baseline_kind")
    if kind == "per_task_median":
        return (
            f"{dim}={d['value']:.4g}/条（{_outlier_baseline_label(d)} "
            f"{d['median']:.4g}/条，分母 {d.get('task_count')}；"
            f"原值 {d.get('raw_value')} 对 组中位 {d.get('raw_median')}{success_note}）"
        )
    if kind == "text_turn_ratio":
        ratio_pct = float(d["value"]) * 100
        return (
            f"{dim}={d.get('text_turn_count')}/{d.get('turns_count')}"
            f"（占比 {ratio_pct:.1f}%，阈值 turns>"
            f"{MIDFLIGHT_TEXT_TURNS_MIN_TURNS} 且占比>"
            f"{MIDFLIGHT_TEXT_TURNS_RATIO_THRESHOLD * 100:.0f}%{success_note}）"
        )
    return (
        f"{dim}={d['value']}（{_outlier_baseline_label(d)} "
        f"{d['median']}{success_note}）"
    )


def _midflight_event_summary(entry: dict) -> str:
    """error/stderr 事件首条摘要（≤ _MIDFLIGHT_EVENT_SUMMARY_MAX 字符）。

    error 终态行形如 {"type": "error", "error": …, "exit_code": …}（run_files
    append_run_error）；stderr 兜底行形如 {"type": "stderr", "line": …}
    （runner stderr 守护线程）。取首个非空文本字段，缺失时整行 repr 兜底。
    """
    for key in ("error", "line", "message"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:_MIDFLIGHT_EVENT_SUMMARY_MAX]
    return str(entry)[:_MIDFLIGHT_EVENT_SUMMARY_MAX]


def _scan_run_midflight(path, max_lines: int = MIDFLIGHT_SCAN_MAX_LINES) -> Dict[str, Any]:
    """单 run 事件流深扫（design D2，流式逐行、有界内存）。

    逐行迭代 + 单行 json.loads（失败跳过——半行交错/噪声行不阻断）构建事件
    生成器，喂 latency.latency_samples_from_events（延迟导入；生成器入口是其
    既有契约）采样 API 往返，latency_stats 算 stall 计数与最长往返；同一遍
    累计中途 error/stderr 事件计数与首条摘要（≤140 字符；first_stderr 跳过
    CLI 启动期诊断噪声行——D2，计数按噪声分离：stderr_count 只计非噪声行，
    噪声行单独计入 stderr_noise_count）。单行可能数 MB
    （assistant 全量消息体），MUST NOT 整文件读入内存；超过 max_lines 行停止
    并置 truncated 标记。

    Returns: {rounds, stalls, max_gap, error_count, stderr_count,
        stderr_noise_count, first_error, first_stderr, truncated}；
        文件不可读时返回零值扫描结果（不抛异常）。
    """
    from core.agent_runner.latency import (  # noqa: PLC0415
        latency_samples_from_events,
        latency_stats,
    )
    from core.agent_runner.provider_circuit import is_cli_stderr_noise  # noqa: PLC0415

    state: Dict[str, Any] = {
        "truncated": False,
        "error_count": 0,
        "stderr_count": 0,
        "stderr_noise_count": 0,
        "first_error": None,
        "first_stderr": None,
    }

    def _iter_events():
        # 截断纪律走 _iter_bounded_lines 单点（truncated 置于共享 state）
        for _i, line in _iter_bounded_lines(path, max_lines, state):
            try:
                entry = json.loads(line)
            except (json.JSONDecodeError, ValueError, MemoryError, RecursionError):
                continue  # 坏行跳过不抛异常（含深嵌套 RecursionError，item 95d17243c4ad）
            if not isinstance(entry, dict):
                continue
            etype = entry.get("type")
            if etype == "error":
                state["error_count"] += 1
                if state["first_error"] is None:
                    state["first_error"] = _midflight_event_summary(entry)
            elif etype == "stderr":
                raw_line = entry.get("line")
                noise = isinstance(raw_line, str) and is_cli_stderr_noise(raw_line)
                if noise:
                    # 噪声行剥离出主计数、单独累计（
                    # split-self-review-stderr-noise-count）：
                    # stderr_count 只计非噪声行，判别单源复用
                    # is_cli_stderr_noise（provider_circuit 收口入口），
                    # 不在本模块复制 pattern。
                    state["stderr_noise_count"] += 1
                else:
                    state["stderr_count"] += 1
                if state["first_stderr"] is None and not noise:
                    # first_stderr 选取跳过 CLI 启动期诊断噪声行
                    # （reduce-cli-stderr-noise-attribution D2）：该噪声
                    # 每 run 恒 1 条、与死因零相关，放任占位会让连续
                    # 两个自省窗口的条目被同一噪声带偏；全噪声时置空。
                    state["first_stderr"] = _midflight_event_summary(entry)
            yield entry

    samples = latency_samples_from_events(_iter_events())
    stats = latency_stats(samples)
    return {
        "rounds": stats["rounds"],
        "stalls": stats["stalls"],
        "max_gap": stats["max"],
        "error_count": state["error_count"],
        "stderr_count": state["stderr_count"],
        "stderr_noise_count": state["stderr_noise_count"],
        "first_error": state["first_error"],
        "first_stderr": state["first_stderr"],
        "truncated": state["truncated"],
    }


def _bounded_per_run_scan(
    items: Iterable[Any],
    path_of: Callable[[Any], Optional[Path]],
    scan_fn: Callable[[Path], Dict[str, Any]],
    build_result: Callable[[Any, Dict[str, Any]], Optional[Dict[str, Any]]],
    warning_text: str,
    window_start: datetime,
    window_end: datetime,
) -> List[Dict[str, Any]]:
    """逐 run 有界扫描共享编排（深扫与 API 停滞聚合同款口径的单点实现）。

    逐 item：``path_of`` 取产物路径（None 跳过）→ stat 复核（不可读跳过）
    → 窗口归属复核（_run_window_attr_ts 终态时刻优先、降级回退起点/mtime，
    与 _iter_window_runs 同径，evo-self-review-window-terminal-attribution
    1.2）→ ``scan_fn`` 有界扫描 → ``build_result`` 出结果行（None 不列）。
    结果保持迭代序。

    降级留痕（两侧既有口径收敛于此，code-review item f916cc5a50d6）：单
    run 扫描异常先登记不阻断其余 run——部分失败逐 run ``warning_text``
    warning 留痕并跳过失败 run；全部 run 扫描失败属采样整体故障（如
    latency 采样函数损坏），上抛首个异常交由调用方既有降级契约「异常降级
    空产出 + warning」留痕——降级必须可观测。
    """
    results: List[Dict[str, Any]] = []
    scan_failures: List[Tuple[str, Exception]] = []
    scanned = 0
    for item in items:
        p = path_of(item)
        if p is None:
            continue
        try:
            stat = p.stat()
        except OSError:
            continue  # 产物已清理/不可读 → 该 run 跳过
        ts = _run_window_attr_ts(p.stem, p, int(stat.st_mtime))
        if ts is None or not _in_window(from_epoch(ts), window_start, window_end):
            continue
        scanned += 1
        try:
            scan = scan_fn(p)
        except Exception as e:
            # 先登记不阻断其余 run（部分失败仅留痕；全失败在循环后升级）
            scan_failures.append((p.stem, e))
            continue
        res = build_result(item, scan)
        if res is not None:
            results.append(res)
    if scan_failures:
        if scanned and len(scan_failures) == scanned:
            # 采样整体故障（零成功）：升级上抛，随外层降级契约留 warning
            raise scan_failures[0][1]
        for run_id, err in scan_failures:  # 部分失败：逐 run warning 留痕
            _logger.warning(warning_text, run_id, err)
    return results


def _collect_midflight_scans(
    project_root,
    outliers,
    window_start: datetime,
    window_end: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """离群 run 事件流深扫编排（tasks 2.2）：仅对初筛离群 run 逐个深扫。

    Args:
        outliers: _collect_metrics_outliers 产出（含 path 事件流文件路径）。
        window_start/window_end: 窗口边界（深扫前复核 run 窗口归属——初筛与
            深扫编排之间时间推进，_run_window_attr_ts 终态时刻优先）。

    Returns: [{run_id, agent_type, terminal, outliers, rounds, stalls, max_gap,
        error_count, stderr_count, stderr_noise_count, first_error,
        first_stderr, truncated}]。
        无离群 run 返回空；path 不存在/读取失败按该 run 空产出跳过（不阻断
        其余 run）。

        降级留痕（对齐 _collect_api_stall_aggregates BUG-01 同款口径）：单
        run 深扫异常不再静默吞——部分失败逐 run ``_logger.warning`` 留痕并
        跳过失败 run；全部 run 深扫失败属采样整体故障（如 latency 导入损
        坏），上抛首个异常交由调用方（第 6 节 ``_collect_midflight_section``）
        既有降级契约「异常降级空产出 + warning」留痕——降级必须可观测。
    """
    if window_end is None:
        window_end = now_utc()

    def _path_of(o):
        path = o.get("path")
        return Path(path) if path else None

    # 逐 run 有界扫描编排收敛于 _bounded_per_run_scan（code-review item
    # f916cc5a50d6）：stat 复核→窗口归属→深扫→失败升级口径单点维护。
    return _bounded_per_run_scan(
        outliers or [],
        _path_of,
        _scan_run_midflight,
        lambda o, scan: {
            "run_id": o.get("run_id"),
            "agent_type": o.get("agent_type"),
            "terminal": o.get("terminal"),
            "outliers": o.get("outliers") or {},
            **scan,
        },
        "self_review: 深扫单 run 异常（跳过该 run） run_id=%s error=%s",
        window_start,
        window_end,
    )


def _scan_run_stall_totals(
    path, max_lines: int = MIDFLIGHT_SCAN_MAX_LINES
) -> Dict[str, Any]:
    """单 run API 停滞聚合扫描（evo-api-stall-signal-grading 2.1，有界流式）。

    与 _scan_run_midflight 同款流式口径：逐行迭代 + 单行 json.loads（坏行跳过
    不抛）、MIDFLIGHT_SCAN_MAX_LINES 行数上限；单行可能数 MB（assistant 全量
    消息体），MUST NOT 整文件读入内存。数据与深扫同源：延迟导入
    latency.latency_samples_from_events 采样 API 往返，latency_stats 出
    stalls/max 与「累计停滞秒」——后者直取同键 latency_stall_total_seconds
    （design D1 单源：该键在 latency_stats 一处求和、下游 MUST NOT 各自
    重算，防口径漂移；与 stalls/max 同源自 samples）。

    ``agent_type``（evo-add-lane-stall-daily-budget-accounting 2.1）：同一遍
    流式迭代内顺带捕获终态 run_metrics 行的车道归属（零额外 IO，design D2
    「同一遍、不新建扫描器」）——行缺 agent_type 时为 None，调用方按 run_id
    前缀推断兜底；截断（truncated）发生在 run_metrics 行之前时同样 None。

    Returns: {stalls, total_stall_seconds, max_stall_seconds, truncated,
    agent_type}；
    truncated 触达行数上限时置 True（与深扫行「 [truncated]」注记同口径，
    聚合行据此区分「全量统计」与「前 max_lines 行统计」）；
    文件不可读时返回零值（stalls=0 → 聚合行不列该 run，不抛异常）。
    """
    from core.agent_runner.latency import (  # noqa: PLC0415
        latency_samples_from_events,
        latency_stats,
    )

    state: Dict[str, Any] = {"agent_type": None}

    def _iter_events():
        # 截断纪律走 _iter_bounded_lines 单点（truncated 置于共享 state）
        for _i, line in _iter_bounded_lines(path, max_lines, state):
            try:
                entry = json.loads(line)
            except (json.JSONDecodeError, ValueError, MemoryError, RecursionError):
                continue  # 坏行跳过不抛异常（含深嵌套 RecursionError，item 95d17243c4ad）
            if isinstance(entry, dict):
                # 车道归属同遍捕获（2.1）：取窗口内最近一条 run_metrics
                # 行（重试链多条时新值胜出，与 _read_terminal_run_metrics
                # 同口径）；行缺 agent_type 不覆盖已捕获值。
                if (entry.get("type") == "run_metrics"
                        and entry.get("agent_type")):
                    state["agent_type"] = str(entry["agent_type"]).strip() or None
                yield entry

    samples = latency_samples_from_events(_iter_events())
    stats = latency_stats(samples)
    return {
        "stalls": stats["stalls"],
        # 累计停滞秒直取 latency_stats 同键（design D1 单源，不本地重算）；
        # 键缺省/None 显式归零，类型恒 float（消费方 _lane_stall_daily_rows
        # 求和与聚合行渲染均按数值格式化）。
        "total_stall_seconds": float(
            stats.get("latency_stall_total_seconds") or 0.0),
        "max_stall_seconds": stats["max"],
        "truncated": state.get("truncated", False),
        "agent_type": state.get("agent_type"),
    }


def _collect_api_stall_aggregates(
    project_root,
    window_start: datetime,
    window_end: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """窗口内 stall 计数>0 的 run 停滞聚合（evo-api-stall-signal-grading 2.1）。

    扫 .fenix/runs 当前目录 ∪ 归档并集去重（口径同 _iter_window_runs /
    _collect_run_files，排除 review- 前缀自省 run——自省 run 不审视自身，
    窗口内 run 在自省执行前被归档不漏列），窗口归属复核
    同深扫口径（_run_window_attr_ts 终态时刻优先）；逐 run 经
    _scan_run_stall_totals 有界流式扫描，stalls==0 的 run 不列。已被深扫覆盖的 run 允许重复出现（不做去重——聚合行与深扫行
    数据同源但列选口径不同：深扫只列初筛离群 run，聚合行列全部停滞 run；
    去重会漏掉「非离群但停滞」的 run，与提案动机相悖）。结果按 run_id 排序
    （确定性渲染，测试锁定该行为）。

    Returns: [{run_id, stalls, total_stall_seconds, max_stall_seconds,
    truncated}]，
    runs 目录缺失/不可读返回空（不阻断摘要与其余各节）。

    降级留痕（verification BUG-01 修复）：逐 run 扫描异常不再静默吞——
    部分失败逐 run ``_logger.warning`` 留痕并跳过失败 run（其余照常聚合）；
    窗口内全部 run 扫描失败属采样整体故障（如 latency 采样函数损坏），
    上抛首个异常交由调用方（第 6 节 ``_collect_midflight_section``）既有
    降级契约「异常降级空产出 + warning」留痕——降级必须可观测。
    """
    if window_end is None:
        window_end = now_utc()
    runs_dir = Path(project_root) / ".fenix" / "runs"
    if not runs_dir.is_dir():
        return []

    def _build_result(p, scan):
        if scan["stalls"] <= 0:
            return None  # stalls=0 不列
        # 车道归属兜底（2.1）：run_metrics 行缺 agent_type（截断先于指标行/
        # 存量行无该键）时按 run_id 前缀推断（纯查表零 IO，与初筛
        # _collect_metrics_outliers 同款兜底），仍取不到落 unknown，不混组。
        lane = scan.get("agent_type")
        if not lane:
            try:
                from core.agent_runner.run_files import (  # noqa: PLC0415
                    infer_run_agent_type,
                )
                lane = infer_run_agent_type(p.stem)[0]
            except Exception:  # noqa: BLE001 — 前缀表不可用不阻断聚合
                lane = None
        scan = dict(scan)
        scan.pop("agent_type", None)  # 防裸 scan 覆盖兜底值（None 洗掉推断）
        return {"run_id": p.stem, "agent_type": lane or "unknown", **scan}

    # 自省 run 不审视自身（对齐 _iter_window_runs 口径）——迭代前过滤；
    # 逐 run 有界扫描编排收敛于 _bounded_per_run_scan（code-review item
    # f916cc5a50d6），stat 复核→窗口归属→扫描→失败升级口径单点维护。
    return _bounded_per_run_scan(
        (
            p
            for p in sorted(_collect_run_files(runs_dir), key=lambda p: p.stem)
            if not p.stem.startswith("review-")
        ),
        lambda p: p,
        _scan_run_stall_totals,
        _build_result,
        "self_review: API 停滞聚合单 run 扫描异常（跳过该 run）"
        " run_id=%s error=%s",
        window_start,
        window_end,
    )


def _lane_stall_daily_rows(
    stall_runs: List[Dict[str, Any]], warn_minutes: int
) -> List[str]:
    """车道级日汇总行渲染纯函数（evo-add-lane-stall-daily-budget-accounting 2.1）。

    把窗口内停滞聚合行按 ``agent_type`` 分组（车道维度），每组产出一行
    「- <lane>: total=<X>s runs=<N> max=<Y>s（<阈值标注>）」：
    - 停滞总秒 = 组内逐 run ``total_stall_seconds`` 求和（值同源
      latency_stats 统计线口径）；
    - run 数 = 组内停滞 run 条数；最大单次 = 组内 ``max_stall_seconds``
      最大者（全 None 落 ``-``）；
    - 阈值标注与 admin_monitor 车道×日告警同源语义：
      ``warn_minutes > 0`` 时标「已超/未超 <N> 分钟阈值」（总秒 >
      分钟×60 即超，provider 拥塞候选）；``warn_minutes == 0`` 标「阈值
      关闭」（0=关闭语义，与告警面一致——汇总行照出、只去掉超限判定）；
      负值/非法由调用方阈值读取 helper 回退缺省 30，不落本函数。

    纯函数：不做 I/O、不读配置；组按 lane 字典序排列（确定性渲染，测试
    锁定）。``agent_type`` 缺失/空的行归入 unknown（与聚合兜底口径一致）。
    """
    grouped: Dict[str, Dict[str, Any]] = {}
    for r in stall_runs:
        lane = str(r.get("agent_type") or "").strip() or "unknown"
        g = grouped.setdefault(lane, {"total": 0.0, "runs": 0, "max": None})
        # 类型守卫（_numeric_dim 同款非 bool 口径）：非数值字段归零渲染，
        # 保证求和/格式化不抛——本函数在 _collect_midflight_section 渲染
        # 体（采集 try 块之外）调用，异常上穿会把整份日报连坐记当日失败，
        # 击穿「仅降级该环节」契约。
        raw_total = r.get("total_stall_seconds")
        g["total"] += float(raw_total) if _numeric_dim(raw_total) else 0.0
        g["runs"] += 1
        mx = r.get("max_stall_seconds")
        if _numeric_dim(mx) and (g["max"] is None or mx > g["max"]):
            g["max"] = mx
    rows: List[str] = []
    for lane in sorted(grouped):
        g = grouped[lane]
        mx_txt = f"{g['max']:.1f}s" if g["max"] is not None else "-"
        if warn_minutes and warn_minutes > 0:
            over = g["total"] > warn_minutes * 60
            note = (
                f"已超 {warn_minutes} 分钟阈值（provider 拥塞候选）"
                if over
                else f"未超 {warn_minutes} 分钟阈值"
            )
        else:
            note = "阈值关闭（admin.lane_stall_warn_minutes=0）"
        rows.append(
            f"- {lane}: total={g['total']:.1f}s runs={g['runs']} "
            f"max={mx_txt}（{note}）"
        )
    return rows


def _collect_rescue_traces(
    project_root, window_start: datetime, window_end: Optional[datetime] = None
) -> Dict[str, Dict[str, Any]]:
    """编排层救回痕迹归集（design D3 / tasks 3.1）。

    流式扫描 .fenix/logs/fenix-harness.log，仅扫主日志（第 4 节日志节
    collect_log_errors 已按 code-review item 2a855b65782c 补扫轮转
    fenix-harness.log.1，本节轮转口径与其有意独立、不回扫 .1：窗口早于当前
    日志起点（轮转）时按日志起点自然截断，轮转窗口内救回痕迹少计属
    已知取舍），按
    _RESCUE_TRACE_PATTERNS「关键词 → 组件」成对过滤窗口内日志行，归组计数 +
    每组至多 _RESCUE_TRACE_SAMPLE_MAX 条样本（时间戳 + message 截断）。不按
    run_id 关联（部分行只有 spec 名，强行关联引入第三个解析口径）。

    行数无上限为接受的有意取舍（code-review item ac8d222d834e，与
    MIDFLIGHT_SCAN_MAX_LINES 有界扫描纪律的有意分叉）：内存为流式逐行有界、
    每日至多一次，且与 collect_log_errors 同属既有六源无界扫描模式；日志在
    两次轮转间膨胀时 CPU 随日志体积线性放大属潜在开销而非故障，故不加上限
    与 truncated 注记。

    Returns: {关键词: {count, samples: ["<ts> [<component>] <message截断>"]}}；
    日志缺失/读取失败降级空 dict（不阻断自省）。
    """
    if window_end is None:
        window_end = now_utc()
    log_path = Path(project_root) / ".fenix" / "logs" / "fenix-harness.log"
    if not log_path.is_file():
        return {}
    groups: Dict[str, Dict[str, Any]] = {}
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError, MemoryError, RecursionError):
                    # 坏行跳过不抛异常（含深嵌套 RecursionError，item 95d17243c4ad）
                    continue
                if not isinstance(entry, dict):
                    continue
                component = entry.get("component")
                message = entry.get("message")
                if not isinstance(message, str) or not message:
                    continue
                if not _in_window(
                    _iso_to_aware_dt(entry.get("timestamp")), window_start, window_end
                ):
                    continue
                for pat in _RESCUE_TRACE_PATTERNS:
                    if pat["component"] == component and pat["keyword"] in message:
                        g = groups.setdefault(
                            pat["keyword"], {"count": 0, "samples": []}
                        )
                        g["count"] += 1
                        if len(g["samples"]) < _RESCUE_TRACE_SAMPLE_MAX:
                            g["samples"].append(
                                f"{entry.get('timestamp', '')} [{component}] "
                                f"{message[:_RESCUE_TRACE_SAMPLE_MSG_MAX]}"
                            )
                        break  # 一行只归入最先命中的模式
    except OSError:
        return {}
    return groups


def collect_log_errors(
    project_root,
    window_start: datetime,
    limit: int = 20,
    window_end: Optional[datetime] = None,
) -> Dict[str, Any]:
    """[window_start, window_end) 窗口（调度侧为 [last_run_at, now] 增量，
    首跑回退 24h）fenix-harness.log ERROR 聚合：总数 + 最近 limit 条样本
    （含时间戳/组件/消息）。

    窗口跨轮转时补扫 fenix-harness.log.1（code-review item 2a855b65782c，对齐
    load_run_metric 读侧轮转回退口径），窗口内早于当前日志起点的 ERROR
    不再漏计；更深的轮转（.2..）与 load_run_metric 同样不回扫。

    window_end 为调用侧贯穿传入的冻结快照值（code-review item
    bf3b2bc56a05：与同一份日报其余各节共用同一上界）；None 时函数入口
    冻结 now_utc() 兜底（直调兼容）。
    """
    # 快照化：聚合启动时冻结窗口上界（调用侧贯穿传入时用调用侧快照）
    if window_end is None:
        window_end = now_utc()

    # .1 先于主日志扫描（时间序：轮转在前、当前在后），样本截尾仍取最近
    # limit 条，与单文件口径一致。
    logs_dir = Path(project_root) / ".fenix" / "logs"
    # 有界驻留（对齐 _collect_rescue_traces 的样本上限口径）：deque 只保留
    # 最近 limit 条完整 dict，计数独立累加，使驻留内存与 limit 而非窗口内
    # ERROR 总量挂钩；limit<=0 时 maxlen=0 等价「只计数不渲染样本」原口径。
    errors: deque = deque(maxlen=limit if limit > 0 else 0)
    error_count = 0
    for log_path in (logs_dir / "fenix-harness.log.1", logs_dir / "fenix-harness.log"):
        if not log_path.is_file():
            continue
        try:
            with log_path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        entry = json.loads(line)
                    except (json.JSONDecodeError, MemoryError, RecursionError):
                        # 坏行跳过不抛异常（含深嵌套 RecursionError，item 95d17243c4ad）
                        continue
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("level") != "ERROR":
                        continue
                    if not _in_window(
                        _iso_to_aware_dt(entry.get("timestamp")), window_start, window_end
                    ):
                        continue
                    errors.append(entry)
                    error_count += 1
        except OSError:
            pass
    samples = [
        f"{e.get('timestamp', '')} [{e.get('component', '')}] " f"{str(e.get('message', ''))[:200]}"
        for e in errors
    ]
    return {"error_count": error_count, "samples": samples}


def parse_todo_blocks(text: str) -> Tuple[List[str], List[Tuple[str, List[str]]]]:
    """todo.md 全文 → (前置行, [(日期, 节体行), ...])。

    日期节以 ``## YYYY-MM-DD`` 起，节体不含该标题行；非日期的 ``##`` 行
    原样并入所在块（或首个日期节之前的前置区），保证重组时逐字保留。
    条目收集与闭环移除共用同一解析口径。
    """
    preamble: List[str] = []
    blocks: List[Tuple[str, List[str]]] = []
    cur_date: Optional[str] = None
    cur_lines: List[str] = []
    for line in text.splitlines():
        m = _TODO_DATE_RE.match(line)
        if m:
            if cur_date is not None:
                blocks.append((cur_date, cur_lines))
            cur_date, cur_lines = m.group(1), []
        elif cur_date is None:
            preamble.append(line)
        else:
            cur_lines.append(line)
    if cur_date is not None:
        blocks.append((cur_date, cur_lines))
    return preamble, blocks


def _has_todo_date_section(text: str, date_str: str) -> bool:
    """todo.md 是否已存在指定日期节（单源 _TODO_DATE_RE 逐行判定）。

    「当日节已存在」防护共用判定（_append_todo/_skip_review，code-review
    item db701aa8be67）：不再各写内联正则同值副本——契约正则放宽时内联
    形态不认的标题会让防护漏检、重复追加日期节（重复节使条目 id 撞车，
    正是该检查要防的事故形态）。
    """
    for line in text.splitlines():
        m = _TODO_DATE_RE.match(line)
        if m and m.group(1) == date_str:
            return True
    return False


def _load_existing_with_head_rescue(
    todo_path: Path, project_root: Path, restore_enabled: bool, logger
) -> Optional[str]:
    """读 todo.md 工作树现状；为空/缺失而 HEAD 版非空时自 HEAD 恢复基线。

    回写前自愈（evo-self-review-todo-head-restore R1）：台账曾被整文件清空
    而 daemon 回写路径读到空文件直接按空基线写，历史内容即从工作树与 HEAD
    双重缺席（2026-10-09 实证）。_append_todo/_skip_review/_remove_resolved
    取基线统一改经本助手：git show HEAD:.fenix/todo.md 读回基线并 WARNING
    留痕；恢复+写在调用方既有的 with_file_lock 同一把锁内完成，原子落盘。
    git 口径与 _commit_todo 一致（subprocess 只读、30 秒超时）。

    失败静默回退：git show 失败（非 git 仓库/无 HEAD 版本/超时/OSError）按
    现状（空串）回退，台账写入主路径永不因防护而失败。工作树读失败分流
    （code-review item 60d69f81af3f）：实存文件的 OSError（EIO/权限抖动等）
    不再归并为空串触发 HEAD 恢复——否则可能以更旧的 HEAD 基线整文件回写，
    静默吞掉工作树未提交条目；改记 WARNING 并返回 None（放弃本次回写信号，
    调用方按既有失败路径放弃写、文件不动）。仅 FileNotFoundError（is_file
    判定后被并发删除的竞态）与真空文件/缺失仍走恢复。restore_enabled=false
    （todo_head_restore 开关关闭，有意清空豁免）跳过恢复且不落恢复 WARNING。
    """
    existing = ""
    if todo_path.is_file():
        try:
            existing = todo_path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            existing = ""  # 判定后被并发删除 → 按缺失走既有恢复
        except OSError as e:
            logger.warning(
                "self_review",
                f"todo.md 工作树读失败（{e}），放弃本次回写以防旧基线覆盖未提交条目",
            )
            return None
    if not restore_enabled or existing.strip():
        return existing
    try:
        head = subprocess.run(
            ["git", "-C", str(project_root), "show", "HEAD:.fenix/todo.md"],
            # [fenix-ignore:8c0545afde33] 误报：本 run 未传 text=True，bytes 捕获后下方 decode("utf-8", "replace") 已容错解码，非 UTF-8 字节不会抛 UnicodeDecodeError 逃逸
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return existing
    if head.returncode == 0 and head.stdout.strip():
        logger.warning(
            "self_review",
            "todo.md 工作树为空而 HEAD 版非空，回写前自 HEAD 恢复基线"
            f"（{len(head.stdout)} 字节）；如系有意清空请复核或设 todo_head_restore=false",
        )
        return head.stdout.decode("utf-8", "replace")
    return existing


# read_todo=false 时 {todo_entries} 段的显式未收集陈述
# （evo-add-self-review-todo-fallback-honesty）：归因 read_todo 关闭，
# 与 render_todo_entries 空清单的「（近3日窗口内无既有条目）」（真收集后
# 的可核实结论）可分辨。
TODO_ENTRIES_NOT_COLLECTED = "（read_todo 关闭，未收集既有条目）"

# read_todo=true 但 todo.md 实存而读取失败（OSError，瞬时 IO/权限抖动）时的
# 显式未收集陈述（code-review item 3f3d461588e7）：同样必须与空清单渲染的
# 「（近3日窗口内无既有条目）」（真收集后的可核实结论）可分辨——读失败
# （todo.md 可能实存窗口内条目）不得以「窗口无条目」误导回顾 agent 跳过
# 本轮闭环判定与移除。
TODO_ENTRIES_READ_FAILED = "（todo.md 读取失败，本轮未收集既有条目）"


def render_todo_entries(entries: List[Dict[str, str]]) -> str:
    """把闭环判定条目渲染为 ID 标注清单（注入 self-review prompt 用）。"""
    if not entries:
        return f"（近{CLEANUP_WINDOW_DAYS}日窗口内无既有条目）"
    lines: List[str] = []
    last_date: Optional[str] = None
    last_section: Optional[str] = None
    for e in entries:
        if e["date"] != last_date:
            lines.append(f"## {e['date']}")
            last_date, last_section = e["date"], None
        if e["section"] != last_section:
            lines.append(f"### {e['section']}")
            last_section = e["section"]
        lines.append(f"- [{e['id']}] {e['text']}")
    return "\n".join(lines)


class SelfReviewScheduler:
    """每日自省调度器：调度判定 + 数据聚合 + todo.md 产物 + 自动提交。

    由 admin_monitor 巡检循环每轮调用 ``check_and_run()``；``agent_runner``
    提供 ``run_self_review``（None 时只判定、不执行并把失败记告警）。
    """

    # 内存级当日去重（code-review item bff315ccd916）：_save_state 写盘失败
    # （磁盘满/权限/IO 故障）时 last_run_date 未落盘，磁盘判重失效，巡检每轮
    # 会重新触发完整自省形成失败风暴。实例由 admin_monitor 每巡检轮重建，
    # 故按 project_root 记在类属性上（进程级；进程重启标记自然失效属可接受
    # 语义，不持久化）。
    _mem_ran_today: Dict[str, str] = {}

    def __init__(
        self, config: dict, project_root, logger, state_machine, agent_runner=None, store=None
    ):
        self.config = config
        self.project_root = Path(project_root)
        self.logger = logger
        self.state_machine = state_machine
        self.agent_runner = agent_runner
        # admin store（记失败告警）；None 时用默认路径构造
        if store is not None:
            self.store = store
        else:
            from .admin_store import AdminStore

            self.store = AdminStore(self.project_root, logger)

    # ── 调度判定（design D1） ──────────────────────────────────

    def check_and_run(self) -> dict:
        """巡检检查点：enabled && 本地时间 ≥ run_at && 今日未执行 → 触发。

        数据聚合与活动判定窗口 = [last_run_at, now] 增量（2026-09-08 用户
        决策：自然日触发取代 24h 滚动窗口——run_at 是当日触发点，审查范围
        是上次执行以来的增量；成功/失败/占位跳过都写 last_run_date=today，
        当日不再重试，失败次日 run_at 自然重试——失败路径保留 last_run_at
        不前移（_save_state advance_anchor=False），本次已聚合但未产出回顾
        的窗口内容次日仍落在增量窗口内被真正覆盖）。返回结果 dict（触发与否/
        原因/结果）供测试与审计。enabled=false 时全链路零动作（不调度、不
        执行、不写文件）。无 last_run_at（首跑/旧格式状态文件）回退 24h
        窗口；手动触发通道 = 删除状态文件；把 last_run_date 改为昨日仅解除
        同日防重复（窗口仍从 last_run_at 起算，当日节已存在时不追加）。
        """
        from .config import ConfigLoader

        sr = ConfigLoader.get_self_review_config(self.config)
        if not sr["enabled"]:
            return {"triggered": False, "reason": "disabled"}

        now = now_utc()
        # 本地日期只读一次并贯穿复用（code-review item 1649aa00b39a）：run_at
        # 判定、同日防重复与 last_run_date 写值各自独立读钟时，判定通过后恰
        # 跨本地午夜会让 today 落到次日——本次自省以次日名义执行并占掉次日
        # 防重复键，次日 run_at 的正常触发被 already_ran_today 跳过。
        local_date = now_local().date()
        today = local_date.isoformat()
        # run_at 人类时刻按本地墙钟折算 aware（D2）；「今日」取本地自然日
        # （now_utc().date() 在本地凌晨会落在前一 UTC 日，MUST NOT 用）。
        if now < _parse_run_at(sr["run_at"], local_date):
            return {"triggered": False, "reason": "before_run_at"}

        # 同日防重复：成功/失败/占位跳过都写 last_run_date=today；磁盘状态
        # 之外并集内存级标记（code-review item bff315ccd916）——写盘失败时
        # last_run_date 未落盘，任一命中即跳过，防风暴语义不因写盘瞬时故障
        # 失效
        if (
            self._load_state().get("last_run_date") == today
            or SelfReviewScheduler._mem_ran_today.get(str(self.project_root))
            == today
        ):
            return {"triggered": False, "reason": "already_ran_today"}

        # 增量窗口锚点：上次执行时刻；无（首跑/旧格式）回退 24h。回读失败
        # （IO 故障/JSON 损坏）同样回退 24h，但须即时留 WARNING：否则
        # [真实锚点, 24h 前] 区间的窗口内容当日不被审查且无任何留痕（此前
        # 仅后续失败路径 _save_state(advance_anchor=False) 才补记）。
        # （code-review item fe975576ca8b；此处每日至多执行一次——同日防
        # 重复判定在前——WARNING 无风暴风险，防风暴语义不变。）
        anchor_degraded: List[str] = []
        last_run_at = self._load_last_run_at(degraded_out=anchor_degraded)
        if anchor_degraded:
            self.logger.warning(
                "self_review",
                "增量窗口锚点 last_run_at 回读失败，本次增量窗口回退 24h 口径: "
                f"{anchor_degraded[0]}",
            )
        window_start = last_run_at if last_run_at is not None else now - timedelta(hours=24)
        # 时钟回拨单调性保护（code-review item abbf8a48c214）：last_run_at 晚于
        # 当前时刻（VM 快照恢复/NTP 步进或状态文件被写成未来值）时增量窗口倒挂
        # （window_start > window_end），_in_window 下界 ≤ 上界恒假 → 窗口遍历
        # 恒空 → 必然走零活动跳过路径。记 WARNING 视为时钟异常；锚点不回退由
        # _save_state 的单调性守卫承担（此处提前留痕便于对齐异常根源）。
        if last_run_at is not None and last_run_at > now:
            self.logger.warning(
                "self_review",
                "增量窗口锚点 last_run_at 晚于当前时刻（时钟回拨或状态文件异常），"
                "本次增量窗口倒挂恒空、按零活动跳过且锚点不回退: "
                f"{to_storage(last_run_at)}",
            )

        # 触发：成功/失败都写 last_run_date=today（失败当日不重试，次日
        # run_at 自然重试）。顶层兜底：未被 _execute_review 内层 try 捕获的
        # 意外异常（零活动判定/摘要聚合/todo 读取与渲染等段）也记告警并写
        # last_run_date=today，使「失败当日不重试（防风暴）」对全部失败形态
        # 成立——否则确定性异常会随巡检轮（分钟级）全天循环完整触发。
        try:
            return self._execute_review(today, sr, window_start)
        except Exception as e:
            self._record_failure_alert(f"{today}: 自省执行意外异常: {e}")
            # 失败路径不前移增量窗口锚点（保留 last_run_at），本次窗口内容
            # 次日仍落在窗口内被真正覆盖
            self._save_state(today, advance_anchor=False)
            return {
                "triggered": True,
                "ok": False,
                "reason": f"unexpected_error: {e}",
                "date": today,
            }

    def _execute_review(self, today: str, sr: dict, window_start: datetime) -> dict:
        """执行一次自省：聚合窗口数据 → 发起 run → 追加 todo.md → 提交。"""
        if self.agent_runner is None:
            self._record_failure_alert(f"{today}: agent_runner 不可用（未装配），无法执行自省")
            self._save_state(today, advance_anchor=False)
            return {"triggered": True, "ok": False, "reason": "no_runner", "date": today}

        # 零活动防护：窗口 [last_run_at, now] 内无任何 SPEC run（review-
        # 自省 run 已排除）→ 不唤醒 admin，仅在 todo.md 记一句占位并跳过
        # （2026-09-05 用户决策，窗口 2026-09-08 起为增量窗口）。
        # 窗口分类遍历（逐 run 读尾 3 行 + 幻影守卫查日志索引）一次物化、
        # 三处共享（code-review item 8c9ee042a091）：零活动判定、摘要的
        # runs 统计与失败样本消费同一份 _iter_window_classified_runs 产出，
        # 消除同轮自省对窗口 run 的重复全量分类重扫。
        # 窗口上界一次冻结（code-review item bf3b2bc56a05）：分类物化与摘要
        # 全节共用同一上界，消除两处 now_utc() 冻结点之间新落 run 的口径错位。
        window_end = now_utc()
        classified_runs = list(
            _iter_window_classified_runs(self.project_root, window_start, window_end)
        )
        stats = collect_runs_stats(
            self.project_root, window_start, pre_classified=classified_runs
        )
        if stats["total"] == 0:
            return self._skip_review(
                today,
                todo_head_restore=sr.get("todo_head_restore", True),
                anchor_at=window_end,
            )

        daily_summary = self.collect_daily_summary(
            window_start, pre_classified=classified_runs, window_end=window_end
        )
        # 闭环判定条目（read_todo=true 时收集窗口内既有条目并 ID 标注注入）
        cleanup_entries: List[Dict[str, str]] = []
        todo_md = None
        # read_todo=false 时注入显式未收集陈述（evo-add-self-review-todo-
        # fallback-honesty）：未收集与「真收集为空」是两种状态，不得共用
        # 「（近3日窗口内无既有条目）」——否则回顾 agent 会在 .fenix/todo.md
        # 实存窗口内条目时据误导性文案声称窗口无条目（2026-10-05 potplayer-
        # base 实证）。显式字符串经 run_self_review 的 ``todo_entries or ""``
        # 归一非空透传不吞。
        todo_entries = TODO_ENTRIES_NOT_COLLECTED
        if sr.get("read_todo"):
            todo_md = self._read_todo()
            collected = self._collect_recent_entries(today)
            if collected is None:
                # 读失败（item 3f3d461588e7）：注入显式「读取失败未收集」
                # 陈述而非空窗口结论——读失败时 todo.md 可能实存窗口内条目，
                # 「近3日窗口内无既有条目」会误导回顾 agent 跳过闭环判定；
                # 闭环移除清单按空处理（fail-open，不误删）。
                cleanup_entries = []
                todo_entries = TODO_ENTRIES_READ_FAILED
            else:
                cleanup_entries = collected
                todo_entries = render_todo_entries(collected)

        try:
            result = self.agent_runner.run_self_review(today, daily_summary, todo_md, todo_entries)
        except Exception as e:
            self._record_failure_alert(f"{today}: run_self_review 异常: {e}")
            self._save_state(today, advance_anchor=False)
            return {"triggered": True, "ok": False, "reason": f"exception: {e}", "date": today}

        if not result.success:
            # evo-add-run-terminal-artifact-salvage：run 判死后若成品已写盘并被
            # 框架保全为 <out>.failed，告警附「产物已产出未采纳」标记与副本路径
            # 捞回指引。不自动采纳——台账（todo.md）零改写、锚点不推进，与
            # 无损失败路径一致（getattr 兼容无该字段的旧结果替身）。
            salvage_path = getattr(result, "salvage_path", "") or ""
            self._record_failure_alert(
                f"{today}: 自省 run 失败（run_id={result.run_id}）: {result.error}",
                salvage_path=salvage_path,
                run_id=result.run_id,
            )
            self._save_state(today, advance_anchor=False)
            return {
                "triggered": True,
                "ok": False,
                "reason": "run_failed",
                "date": today,
                "run_id": result.run_id,
                "salvage_path": salvage_path,
            }

        try:
            written, appended = self._apply_todo_update(
                today, result, cleanup_entries,
                todo_head_restore=sr.get("todo_head_restore", True),
            )
        except Exception as e:
            self._record_failure_alert(f"{today}: todo.md 追加失败: {e}")
            self._save_state(today, advance_anchor=False)
            return {"triggered": True, "ok": False, "reason": f"append_error: {e}", "date": today}

        committed = self._commit_todo(today)
        # 锚点回写取本次聚合冻结的 window_end 而非状态落盘时刻（code-review
        # item af4335da489a）：自省 run 同步执行期间（[window_end, 状态落盘]，
        # 分钟级）新完成的 SPEC run 不在本轮窗口内，锚点若取落盘时刻会把它们
        # 永久排除出下轮增量窗口；取 window_end 使相邻两轮窗口无缝衔接（失败
        # 路径 advance_anchor=False 的可覆盖语义不受影响）。
        self._save_state(today, anchor_at=window_end)
        self.logger.info(
            "self_review",
            f"每日自省完成 {today}（todo.md 已追加："
            f"{'是' if appended else '否（当日节已存在）'}，"
            f"commit: {'ok' if committed else 'skipped/failed'}）",
        )
        return {
            "triggered": True,
            "ok": True,
            "date": today,
            "todo_written": str(written),
            "committed": committed,
        }

    # ── 零活动防护（2026-09-05 用户决策） ─────────────────────

    def _todo_head_restore_enabled(self) -> bool:
        """todo_head_restore 生效值（evo-self-review-todo-head-restore R2）。

        调度链经 _execute_review 显式下传 sr 生效值；未显式下传（直调）
        时自查 self.config，与调度判定同源同缺省（True）。
        """
        from .config import ConfigLoader

        return ConfigLoader.get_self_review_config(self.config).get("todo_head_restore", True)

    def _skip_review(
        self,
        today: str,
        todo_head_restore: Optional[bool] = None,
        anchor_at: Optional[datetime] = None,
    ) -> dict:
        """窗口零 SPEC 活动跳过：不发起 run（不唤醒 admin），仅在 todo.md
        记一句占位，照常提交 + 写状态文件（当日不再重试）。

        anchor_at（code-review item fdd9e74d2a55）：透传 _save_state 的锚点
        时刻；调度链传入口冻结的 window_end（与成功路径 af4335da489a 同口径），
        占位写入与 _commit_todo 期间完成的 SPEC run 不被挤出下轮增量窗口；
        None 时维持取状态落盘时刻的既有口径（直调兼容）。

        占位写为日期节下的裸 bullet（无小节）——_collect_recent_entries 只
        收小节下条目，故不进闭环判定清单、也不参与闭环移除，作为「当天执行
        过调度但无可回顾内容」的痕迹保留。当日节已存在（状态文件丢失重跑）
        时不重复追加。占位写入失败仅记 WARNING，不影响跳过语义。
        """
        todo = self.project_root / ".fenix" / "todo.md"
        if todo_head_restore is None:
            todo_head_restore = self._todo_head_restore_enabled()

        # 读-改-写整段置于 todo.md 同一把 flock 内（同 _append_todo 的加锁
        # 契约）：core.evolution.write_todo_marker 是 todo.md 的第二个写入者，
        # 裸读裸写会用陈旧副本覆盖并发落下的更新。
        from core.fs_utils import with_file_lock  # noqa: PLC0415 —— 与 evolution 共用同一把锁

        def _do() -> None:
            try:
                # 空文件/缺失而 HEAD 版非空时自 HEAD 恢复基线（回写前自愈）
                existing = _load_existing_with_head_rescue(
                    todo, self.project_root, todo_head_restore, self.logger
                )
                if existing is None:
                    return  # 读失败（助手已 WARNING 留痕）→ 放弃本次占位回写
                if not _has_todo_date_section(existing, today):
                    block = f"## {today}\n\n- 自上次自省以来无 SPEC 活动，跳过自省。\n"
                    if existing.strip():
                        _atomic_write_text(todo, existing.rstrip("\n") + "\n\n" + block)
                    else:
                        todo.parent.mkdir(parents=True, exist_ok=True)
                        _atomic_write_text(todo, block)
            except OSError as e:
                self.logger.warning("self_review", f"{today}: 零活动占位写入 todo.md 失败: {e}")

        with_file_lock(todo, _do)
        self._commit_todo(today)
        # 锚点回写取调用侧冻结的 window_end 而非状态落盘时刻（code-review
        # item fdd9e74d2a55）：占位写入与 _commit_todo（git add/commit/push，
        # 分钟级超时上限）期间完成的 SPEC run 既不在本轮窗口、又晚于下轮
        # 窗口起点，锚点取落盘时刻会将其永久排除；anchor_at=None（直调）
        # 维持落盘时刻既有口径。
        self._save_state(today, anchor_at=anchor_at)
        self.logger.info(
            "self_review", f"{today}: 自上次自省以来无 SPEC 活动（0 run），跳过自省（未唤醒 admin）"
        )
        return {
            "triggered": True,
            "ok": True,
            "date": today,
            "skipped": True,
            "reason": "no_spec_activity",
        }

    # ── 六源数据摘要（spec 场景锁定数据源清单） ───────────────

    def collect_daily_summary(
        self,
        window_start: datetime,
        pre_classified=None,
        window_end: Optional[datetime] = None,
    ) -> str:
        """聚合窗口数据摘要：STATE 终态 / runs 统计 / admin 告警与处置 /
        日志 ERROR / 近 3 日 git 提交 / 中途信号六源。

        窗口 = [window_start, window_end)（归属判定左闭右开，见 _in_window），
        其中 window_end 为调用侧贯穿传入
        的冻结快照值（code-review item bf3b2bc56a05：调度侧一次冻结后全节
        共用，头部窗口行与各节上界一致）；None 时函数入口冻结 now_utc()
        兜底（直调兼容），聚合执行期间不再调用实时时钟判定窗口归属。输出
        markdown 文本块，作为自省 prompt 的「数据摘要」注入（与人工复盘同
        源）。任一源读取失败降级为空段（不阻断自省）。

        pre_classified（code-review item 8c9ee042a091）：调用侧已物化的
        _iter_window_classified_runs 分类产出，透传给 runs 统计与失败样本
        两节共享，避免同轮自省重复执行窗口分类遍历；None 时各自原地扫描
        （直调兼容，同样消费贯穿的 window_end）。
        """
        # 快照化：聚合启动时冻结窗口上界（调用侧贯穿传入时用调用侧快照）
        if window_end is None:
            window_end = now_utc()

        lines = [
            "# 数据摘要",
            f"窗口: {window_start.astimezone():%Y-%m-%d %H:%M} ~ "
            f"{window_end.astimezone():%Y-%m-%d %H:%M}（本地时间，自上次自省以来）",
            "",
        ]

        # 1. STATE 终态分布
        lines.append("## 1. STATE 终态分布")
        dist = self._collect_state_distribution()
        if dist:
            for status in sorted(dist):
                lines.append(f"- {status}: {dist[status]}")
        else:
            lines.append("- （无 spec 记录）")
        lines.append("")

        # 2. runs 统计
        lines.append("## 2. runs 统计（窗口内）")
        stats = collect_runs_stats(
            self.project_root,
            window_start,
            pre_classified=pre_classified,
            window_end=window_end,
        )
        lines.append(f"- 总 run 数: {stats['total']}")
        lines.append(f"- 成功: {stats['succeeded']}")
        lines.append(f"- 失败: {stats['failed']}")
        lines.append(f"- 秒挂: {stats['instant_hang']}")
        lines.append(f"- 超时: {stats['timeout']}")
        lines.append(f"- 丢弃/空: {stats['dropped']}")
        # phantom-running-guard 1.4（design D5）：三新桶行插于「丢弃/空」与
        # 「在跑/无终态」之间，形态为增量加行、不改既有行文案；「在跑/无终
        # 态」保留、语义收窄为真实在跑/近期无终态，不再被弃置件稀释。
        lines.append(f"- 弃置/重试件: {stats['superseded']}")
        lines.append(f"- 其他终态: {stats['ended']}")
        lines.append(f"- 无终态残留: {stats['stale']}")
        lines.append(f"- 在跑/无终态: {stats['running']}")
        # 失败样本可追溯：run_id + 命中标记/信号摘要（spec 可追溯要求）。
        # 不以守卫后的 failed 计数为门：全部失败皆幻影时 stats["failed"]==0，
        # 样本收集仍须执行以产出 self_review_phantom_failure 告警（无真实
        # 失败时返回空列表，「失败样本」节不渲染，输出形态不变）。
        samples = collect_failed_run_samples(
            self.project_root,
            window_start,
            store=self.store,
            logger=self.logger,
            pre_classified=pre_classified,
            window_end=window_end,
        )
        if samples:
            lines.append("- 失败样本:")
            for s in samples:
                lines.append(f"  - {s['run_id']}: {s['detail']}")
        lines.append("")

        # 3. admin 告警与处置记录
        lines.append("## 3. admin 告警与处置记录（窗口内）")
        # 降级护栏（code-review item 4aa06562afc8）：对齐「任一源读取失败
        # 降级为空段（不阻断自省）」契约——_collect_admin_summary 内
        # admin_store 常量延迟导入等在无 try 路径上执行，异常上穿会把整份
        # 日报连坐记为当日失败；此处与第 6 节同款降级空段 + warning，
        # 单源失败不连坐其余五节。
        try:
            lines.extend(self._collect_admin_summary(window_start, window_end))
        except Exception as e:
            self.logger.warning("self_review", f"admin 记录聚合异常（降级空段）: {e}")
            lines.append("- （admin 记录聚合失败）")
        lines.append("")

        # 4. 日志 ERROR 聚合
        lines.append("## 4. 日志 ERROR 聚合（窗口内）")
        err = collect_log_errors(self.project_root, window_start, window_end=window_end)
        lines.append(f"- ERROR 总数: {err['error_count']}")
        if err["samples"]:
            lines.append("- 最近样本:")
            for s in err["samples"]:
                lines.append(f"  - {s}")
        else:
            lines.append("- （窗口内无 ERROR）")
        lines.append("")

        # 5. 近 COMMIT_LOOKBACK_DAYS 日 git 提交（闭环判定硬证据：问题是否已有对应修复落地）
        lines.append(f"## 5. 近 {COMMIT_LOOKBACK_DAYS} 日 git 提交")
        lines.extend(self._collect_recent_commits())
        lines.append("")

        # 6. 中途信号（含成功 run）（add-self-review-midflight-signals）：
        # 量化初筛离群 / 离群 run 事件流深扫 / 编排救回痕迹三小节，任一环节
        # 异常降级空产出 + warning（不阻断摘要与其余五节），只进摘要不告警。
        lines.append("## 6. 中途信号（含成功 run）")
        lines.extend(self._collect_midflight_section(window_start, window_end))
        lines.append("")

        return "\n".join(lines)

    def _lane_stall_warn_minutes(self) -> int:
        """车道停滞日累计告警阈值（分钟）：``admin.lane_stall_warn_minutes``。

        与 admin_monitor 告警面同源同缺省（30）——两侧共同委托
        ``config.normalize_lane_stall_warn_minutes`` 单一实现（code-review
        item 6ee505211050 前为逐字双份拷贝）：bool 拦截、int() 强转
        （``"45"``→45、``30.5``→30）、负值/非法回退 30，**0 是合法值 =
        关闭**（汇总行照出、仅去掉超限判定，与告警面 0=关闭语义一致）——
        巡检/渲染路径 MUST NOT 因配置脏值中断。

        注意：本口径与 admin_monitor ``_review_stall_minutes`` 的限真 int
        类型口径**不同款**（历史文案「对齐其容错口径」与实现不符，以实现
        为准）。
        """
        from .config import ConfigLoader  # noqa: PLC0415
        from .config import (  # noqa: PLC0415
            normalize_lane_stall_warn_minutes,
        )

        default = 30
        return normalize_lane_stall_warn_minutes(
            ConfigLoader.get(self.config, "admin.lane_stall_warn_minutes", default)
        )

    def _collect_midflight_section(
        self, window_start: datetime, window_end: Optional[datetime]
    ) -> List[str]:
        """第六节「中途信号」渲染：初筛离群 / 深扫 / 救回痕迹三小节。

        各小节「有产出才渲染」；三类信号全空时渲染占位行（形态对齐既有节）。
        任一环节异常降级为该环节空产出 + logger.warning，不阻断摘要与其余
        五节（对齐「任一源读取失败降级为空段」契约）。只读采集，不产生任何
        admin 告警、不写任何文件（自省只读铁律）。
        """
        outliers: List[Dict[str, Any]] = []
        try:
            outliers = _collect_metrics_outliers(self.project_root, window_start, window_end)
        except Exception as e:
            self.logger.warning("self_review", f"中途信号初筛异常（降级空产出）: {e}")

        scans: List[Dict[str, Any]] = []
        try:
            scans = _collect_midflight_scans(
                self.project_root, outliers, window_start, window_end
            )
        except Exception as e:
            self.logger.warning("self_review", f"中途信号深扫异常（降级空产出）: {e}")

        traces: Dict[str, Dict[str, Any]] = {}
        try:
            traces = _collect_rescue_traces(self.project_root, window_start, window_end)
        except Exception as e:
            self.logger.warning("self_review", f"中途信号痕迹归集异常（降级空产出）: {e}")

        # API 停滞聚合（evo-api-stall-signal-grading 2.1）：随本节既有降级
        # 契约——异常降级空产出 + warning，不阻断摘要与其余各节。
        stall_runs: List[Dict[str, Any]] = []
        try:
            stall_runs = _collect_api_stall_aggregates(
                self.project_root, window_start, window_end
            )
        except Exception as e:
            self.logger.warning("self_review", f"中途信号 API 停滞聚合异常（降级空产出）: {e}")

        if not (outliers or scans or traces or stall_runs):
            return ["- （窗口内无中途信号）"]

        lines: List[str] = []
        if outliers:
            # 倍数自 MIDFLIGHT_OUTLIER_MULTIPLIER 渲染（单源，调常量标题不漂移）
            lines.append(
                f"### 初筛离群 run（run_metrics 量化，> 组中位 ×{MIDFLIGHT_OUTLIER_MULTIPLIER}）"
            )
            for o in outliers:
                success = str(o.get("terminal") or "").strip().lower() == "success"
                # 维度片段（evo-refine-midflight-outlier-dims 1.1/1.2）：摊薄
                # 维给摊薄前后两对数字、纯文本轮占比维给计数/占比/双条件阈值，
                # 其余维度维持既有形态（_outlier_dim_text 单点分支）。
                dims = "、".join(
                    _outlier_dim_text(dim, d, success)
                    for dim, d in o["outliers"].items()
                )
                # model 附带（2.2）：指标行有模型标识时在行头注出，供轮次
                # 通胀与模型版本对照；缺省（历史行/未观测）行形态零变化。
                model_v = str(o.get("model") or "").strip()
                model_note = f"，model={model_v}" if model_v else ""
                lines.append(f"- {o['run_id']}（{o['agent_type']}{model_note}）：{dims}")
            lines.append("")
        if scans:
            lines.append("### 离群 run 事件流深扫（API 停滞与中途 error）")
            for s in scans:
                gap = (
                    f" max_gap={s['max_gap']:.1f}s"
                    if isinstance(s.get("max_gap"), (int, float))
                    else ""
                )
                errs = f" 中途error={s['error_count']}" if s.get("error_count") else ""
                # 噪声注记（split-self-review-stderr-noise-count）：
                # stderr_count 已剥离 CLI 启动噪声，噪声行数以同行注记承载——
                # 承接原「保留全量」的取证可见性意图，且让「全噪声」与
                # 「无 stderr」可区分（stderr=0 仍落段）；缺省或为 0（旧
                # scan dict 兼容）不产生注记、行形态同现状。
                noise_n = s.get("stderr_noise_count")
                has_noise = (
                    isinstance(noise_n, int)
                    and not isinstance(noise_n, bool)
                    and noise_n > 0
                )
                if has_noise:
                    stderrs = (
                        f" 中途stderr={s.get('stderr_count') or 0}"
                        f"（另 {noise_n} 条已知 CLI 启动噪声）"
                    )
                else:
                    stderrs = f" 中途stderr={s['stderr_count']}" if s.get("stderr_count") else ""
                trunc = " [truncated]" if s.get("truncated") else ""
                row = f"- {s['run_id']}: stall={s.get('stalls', 0)}{gap}{errs}{stderrs}{trunc}"
                if s.get("first_error"):
                    row += f"\n  - 首条error: {s['first_error']}"
                if s.get("first_stderr"):
                    row += f"\n  - 首条stderr: {s['first_stderr']}"
                lines.append(row)
            lines.append("")
        if traces:
            lines.append("### 编排救回痕迹（fenix-harness.log 关键词归组）")
            summary = "、".join(f"{k}={v['count']}" for k, v in traces.items())
            lines.append(f"- 编排救回痕迹：{summary}")
            for keyword, g in traces.items():
                for smp in g["samples"]:
                    lines.append(f"  - [{keyword}] {smp}")
            lines.append("")
        if stall_runs:
            # API 停滞聚合行（evo-api-stall-signal-grading 2.1）：当日 stall
            # 计数>0 的逐 run 一行「- api-stall: <run_id> stalls=N total=Xs
            # max=Ys」——stalls/max 取 latency_stats（>60s 统计口径），累计
            # 停滞秒取 samples 中 >60s 样本之和（三值同源 samples）。已被深扫
            # 覆盖的 run 允许重复出现（不去重，列选口径不同，见采集函数注）。
            # 超 MIDFLIGHT_SCAN_MAX_LINES 行的 run 追加「 [truncated]」注记
            # （与深扫行同口径，1f12586d0cfb：截断统计不冒充全量）。
            lines.append("### API 停滞聚合（stall 计数>0 的 run）")
            for r in stall_runs:
                # 类型守卫（_numeric_dim 同款）：非数值字段归零渲染，
                # 保证下方 :.1f 格式化不抛（对齐同函数 max_gap 守卫先例）。
                total = r.get("total_stall_seconds")
                total = float(total) if _numeric_dim(total) else 0.0
                mx = r.get("max_stall_seconds")
                mx_txt = (
                    f"{mx:.1f}s" if _numeric_dim(mx) else "-"
                )
                trunc = " [truncated]" if r.get("truncated") else ""
                lines.append(
                    f"- api-stall: {r['run_id']} stalls={r['stalls']} "
                    f"total={total:.1f}s max={mx_txt}{trunc}"
                )
            lines.append("")
            # 车道级日汇总（evo-add-lane-stall-daily-budget-accounting 2.1）：
            # 同一遍扫描的聚合行再按 agent_type 分组出车道汇总（停滞总秒/
            # run 数/最大单次 + 阈值标注），零额外 IO——分组纯消费内存中的
            # stall_runs，不重读任何产物。有停滞 run 才渲染（与上方逐 run
            # 小节同门）。
            lane_rows = _lane_stall_daily_rows(
                stall_runs, self._lane_stall_warn_minutes())
            if lane_rows:
                lines.append("### 车道级日汇总（按 agent_type 分组）")
                lines.extend(lane_rows)
                lines.append("")
        return lines

    def _collect_state_distribution(self) -> Dict[str, int]:
        dist: Dict[str, int] = {}
        try:
            specs = self.state_machine.read_all() or {}
        except Exception:
            return dist
        if not isinstance(specs, dict):
            return dist
        for entry in specs.values():
            status = (entry.get("status") or "unknown") if isinstance(entry, dict) else "unknown"
            dist[status] = dist.get(status, 0) + 1
        return dist

    def _collect_admin_summary(
        self, window_start: datetime, window_end: Optional[datetime] = None
    ) -> List[str]:
        """聚合 admin 记录。

        fixture 项目过滤（alert-noise-governance 4.1）：项目带 fixture:true
        标记时其告警为验证噪音——不进未处理告警计数，以 [fixture] 标注单独
        呈现，不与真实项目告警混排；MUST NOT 删除/改写告警记录本身。标记
        读取失败或无标记按非夹具走既有路径（4.2 fail-open，计数口径与摘要
        结构不变）。

        Args:
            window_start: 窗口下界
            window_end: 窗口上界；None 时为实时 now_utc()
        """
        if window_end is None:
            window_end = now_utc()

        try:
            records = self.store.read_all()
        except Exception:
            return ["- （admin store 读取失败）"]
        window_records = [
            r
            for r in records
            if _in_window(_iso_to_aware_dt(r.get("created")), window_start, window_end)
        ]
        # kind 比对复用 admin_store 常量（延迟导入，与写侧 _record_failure_alert
        # 同款），避免常量值变更时读侧过滤静默失配。
        from .admin_store import DISPOSITION, ESCALATION, SIGNAL  # noqa: PLC0415

        signals = [r for r in window_records if r.get("kind") == SIGNAL]
        escalations = [r for r in window_records if r.get("kind") == ESCALATION]
        dispositions = [r for r in window_records if r.get("kind") == DISPOSITION]
        unhandled = [r for r in escalations if not r.get("handled")]
        # 未处理 escalation 龄期盘点（evo-instant-fail-storm-alert-closeout
        # 2.1）：在全量未 handled 台账上计算（MUST NOT 复用上方窗口过滤集
        # ——调度窗口 [last_run_at, now] 增量内的明细按构造不可能含超 24 小时
        # 条目），窗口内统计行口径不变，龄期注记独立追加。纯报告文本：不写
        # 新告警记录，与 admin_monitor 节流闸零交互；每日调度同日防重
        # （last_run_date）天然幂等。窗口为空但台账存在超龄条目时仍产出提醒
        # ——「静默多日无新告警 + 存量告警悬置」正是目标场景（秒挂风暴升级
        # 告警悬置 >10 小时的事故形态）。
        aging = _unhandled_escalation_aging(records, window_end)
        # 渲染差异参数化（code-review item cb3f3594bb0d）：fixture 与非 fixture
        # 分支共用的统计行骨架、未处理明细循环与「窗口内无 admin 记录」早退块
        # 单点构造，夹具差异只用 detail_tag/升级告警行文案/单列备查行表达，
        # 渲染输出与重构前两分支各自硬编码时逐字一致。
        if _is_fixture_project(self.project_root):
            # 夹具项目（alert-noise-governance 4.1）：未处理计数不含夹具告警
            # （计 0），夹具未处理告警以 [fixture] 标注单列备查（不混入真实
            # 待办口径）；告警记录本身只读不动。
            fixture = True
            detail_tag = "[fixture] "
            upgrade_note = (
                f"（未处理 0 条计入——{len(unhandled)} 条 fixture 告警不计入待办）"
            )
            extra_line: Optional[str] = (
                f"- fixture 未处理升级告警: {len(unhandled)} 条（验证噪音，单列备查）"
            )
        else:
            fixture = False
            detail_tag = ""
            upgrade_note = f"（未处理 {len(unhandled)} 条）"
            extra_line = None
        lines = [
            f"- 信号: {len(signals)} 条",
            f"- 升级告警: {len(escalations)} 条{upgrade_note}",
            f"- 处置记录: {len(dispositions)} 条",
        ]
        if extra_line is not None:
            lines.append(extra_line)
        # 未处理升级告警明细（最高价值的待办证据）
        for u in unhandled[:5]:
            lines.append(
                f"  - {detail_tag}未处理升级 [{u.get('signal_type')}] "
                f"spec={u.get('spec')}: {str(u.get('description') or '')[:160]}"
            )
        if len(unhandled) > 5:
            # 截断注记对齐 _render_escalation_aging_lines 的溢出口径
            # （code-review item a718383d0279）：静默截断让第 6 条起在
            # 本节不可见且无痕
            lines.append(
                f"  - {detail_tag}…另有 {len(unhandled) - 5} 条未处理升级未逐条展开"
            )
        # 龄期盘点注记（全量台账口径，独立于窗口统计）
        lines.extend(_render_escalation_aging_lines(aging, fixture=fixture))
        if not window_records:
            empty_lines = ["- （窗口内无 admin 记录）"]
            if not aging:
                return empty_lines
            return empty_lines + _render_escalation_aging_lines(aging, fixture=fixture)
        return lines

    def _collect_recent_commits(
        self, days: int = COMMIT_LOOKBACK_DAYS, limit: int = 100
    ) -> List[str]:
        """近 N 日 git 提交清单（hash + 本地时间 + 标题），闭环判定的硬证据源。

        非 git 目录 / 无提交 / 命令失败均降级为占位行，不阻断自省。
        """
        # [fenix-ignore:22b3702c344d] 现状可接受：--since 按自然日粒度回看
        # （本地日期 00:00 边界），实时时钟与调用侧冻结 window_end 的秒级
        # 漂移不改变回看边界，与窗口快照纪律（bf3b2bc56a05）的口径偏差在此
        # 记录，不值得为此加参贯穿。
        since = (now_local() - timedelta(days=days)).strftime("%Y-%m-%d 00:00:00")
        try:
            proc = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "log",
                    f"--since={since}",
                    "-n",
                    str(limit),
                    "--pretty=%h %ad %s",
                    "--date=format-local:%m-%d %H:%M",
                ],
                capture_output=True,
                text=True,
                # errors="replace"（code-review item 352bb02e157c，同
                # regression.py current_repo_fingerprint 先例）：text=True 严格
                # 解码遇非 UTF-8 提交主题抛 UnicodeDecodeError（ValueError），
                # 逃出下方 except 兜底击穿当日自省——有损替换解码即可（仅展示）。
                errors="replace",
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ["- （git log 读取失败）"]
        if proc.returncode != 0:
            return ["- （git log 读取失败）"]
        commits = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
        if not commits:
            return [f"- （近 {days} 日无提交）"]
        return [f"- {c}" for c in commits]

    def _read_todo(self) -> Optional[str]:
        """读取 .fenix/todo.md 全文（read_todo=true 时注入 prompt 用）。

        缺失返回 None（等同无全文可注入）；实存但 OSError 读失败记 WARNING
        后返回 None（item 3f3d461588e7，静默吞掉异常会让故障不可见）。
        """
        todo = self.project_root / ".fenix" / "todo.md"
        if not todo.is_file():
            return None
        try:
            return todo.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            self.logger.warning(
                "self_review", f"todo.md 全文读取失败（本轮不注入全文）: {e}"
            )
            return None

    # ── 闭环移除（自省启动时处理前 CLEANUP_WINDOW_DAYS 天记录） ──

    def _collect_recent_entries(self, today: str) -> Optional[List[Dict[str, str]]]:
        """收集运行日前 CLEANUP_WINDOW_DAYS 天窗口内的既有条目（闭环判定对象）。

        返回 ``[{id, date, section, text}]``：id 形如 ``2026-09-04#失误#2``
        （日期#小节#节内序号），text 为条目原文快照（去除 ``- `` 前缀后
        strip）——移除时按 (日期, 小节, 原文) 三元组匹配，防运行期间文件被
        并发编辑（如 dashboard /api/todo）后按序号错删。「（当日无）」占位
        与窗口外日期节不收集。

        文件不存在返回 ``[]``（确实无条目的可核实结论）；实存但 OSError
        读失败记 WARNING 后返回 ``None``（item 3f3d461588e7）——调用方须
        与「真收集为空」区分（prompt 注入显式读取失败陈述，不得渲染空窗口
        结论），闭环移除清单仍按空处理（fail-open）。
        """
        todo = self.project_root / ".fenix" / "todo.md"
        if not todo.is_file():
            return []
        try:
            text = todo.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            self.logger.warning(
                "self_review", f"todo.md 读取失败（本轮既有条目未收集）: {e}"
            )
            return None
        base = datetime.strptime(today, "%Y-%m-%d").date()
        window = {(base - timedelta(days=k)).isoformat() for k in range(1, CLEANUP_WINDOW_DAYS + 1)}
        _preamble, blocks = parse_todo_blocks(text)
        entries: List[Dict[str, str]] = []
        for date, body in blocks:
            if date not in window:
                continue
            section: Optional[str] = None
            counters: Dict[str, int] = {}
            for line in body:
                m = _TODO_SECTION_RE.match(line)
                if m:
                    section = m.group(1)
                    continue
                if section is None or not line.startswith("- "):
                    continue
                item = line[2:].strip()
                if not item or item == _EMPTY_MARKER:
                    continue
                counters[section] = counters.get(section, 0) + 1
                entries.append(
                    {
                        "id": f"{date}#{section}#{counters[section]}",
                        "date": date,
                        "section": section,
                        "text": item,
                    }
                )
        return entries

    def _remove_resolved(
        self,
        entries: List[Dict[str, str]],
        resolved: list,
        todo_head_restore: Optional[bool] = None,
    ) -> List[Dict[str, str]]:
        """按 resolved 清单从 todo.md 移除已闭环条目；返回实际移除清单。

        只处理注入清单（entries）内的 id；命中条件为 (日期, 小节, 原文快照)
        逐字一致——不一致（运行期间文件被并发编辑）跳过该条并记 WARNING，
        绝不按序号盲删。同日期节同小节下逐字相同的重复条目按「块序对齐 id
        序号」核销（code-review item ff0901b2eba8：三元组键不唯一，同文重复
        条目各自可命中各自的 id；4a24ddf3eab1：文件中第 k 个同文块只对位收集
        序第 k 个 id 且该 id 在 resolved 清单才删——仅判后一条时前一同文块
        不再被误删），各自命中只删对应块。条目移除后空小节剔除，
        小节全空的日期节整体剔除；未涉及的日期节逐字保留（涉及块按机器格式
        规范化重渲染）。小节内游离文本行（非 bullet/续行/小节标题）按原
        位置附着所在小节随其回写（code-review item 887f130a16ae：并发编辑
        插入的备注行不再挪到日期节尾部丢失从属关系）。
        """
        todo = self.project_root / ".fenix" / "todo.md"
        if todo_head_restore is None:
            todo_head_restore = self._todo_head_restore_enabled()
        if not todo.is_file() or not resolved or not entries:
            return []
        by_id = {e["id"]: e for e in entries}
        targets: Dict[str, str] = {}  # id -> reason（畸形/未知 id 忽略）
        for item in resolved:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] in by_id:
                targets[item["id"]] = str(item.get("reason") or "")
        if not targets:
            return []
        # 读-匹配-重写整段置于 todo.md 同一把 flock 内（同 _append_todo 的
        # 加锁契约）：core.evolution.write_todo_marker 是 todo.md 的第二个
        # 写入者，先读后写不加锁会用陈旧副本覆盖并发落下的更新。
        from core.fs_utils import with_file_lock  # noqa: PLC0415 —— 与 evolution 共用同一把锁

        def _do() -> List[Dict[str, str]]:
            # 同 _append_todo/_skip_review：空文件而 HEAD 版非空时先恢复基线
            # （同型复用 _load_existing_with_head_rescue），移除在恢复后的
            # 基线上匹配，恢复+重写仍在本锁内原子完成
            text = _load_existing_with_head_rescue(
                todo, self.project_root, todo_head_restore, self.logger
            )
            if not text:
                return []
            # (日期, 小节, 原文快照) -> 同键全部 id（按收集序=文件序；code-
            # review item ff0901b2eba8：三元组键不唯一，同键同文重复条目全部
            # 入列，避免 dict 单值覆盖使后来者永远匹配不上）。收录全部同键 id
            # 而非仅待核销者——块序对位需要完整收集序（4a24ddf3eab1：只录
            # 待核销 id 会让第 k 块错配第 j 个待核销 id，判后一条时误删前一
            # 同文块）。
            match_key: Dict[Tuple[str, str, str], List[str]] = {}
            for eid, e in by_id.items():
                match_key.setdefault((e["date"], e["section"], e["text"]), []).append(eid)
            target_dates = {by_id[eid]["date"] for eid in targets}
            preamble, blocks = parse_todo_blocks(text)
            matched_ids: set = set()
            # 同文块出现序计数（4a24ddf3eab1）：键含日期与小节，跨日期节天然隔离
            occurrence: Dict[Tuple[str, str, str], int] = {}
            new_blocks: List[Tuple[str, List[str]]] = []
            for date, body in blocks:
                if date not in target_dates:
                    new_blocks.append((date, body))  # 未涉及 → 逐字保留
                    continue
                sections: List[Dict[str, Any]] = []
                cur: Optional[Dict[str, Any]] = None
                head: List[str] = []
                pending: Optional[List[str]] = None  # 未决 bullet 块（原文行，含续行）
                skip_block = False  # 上一 bullet 块被移除 → 其缩进续行一并吞掉
                for line in body:
                    is_new_bullet = line.startswith("- ")
                    is_cont = line[:1] in (" ", "\t")
                    if skip_block:
                        if is_cont:
                            continue  # 已删块的续行随块消失
                        skip_block = False
                    if pending is not None:
                        if is_cont:
                            pending.append(line)  # 多行条目的 证据/建议 续行随块
                            continue
                        cur["bullets"].append(pending)  # 非续行 → 块落盘
                        pending = None
                    m = _TODO_SECTION_RE.match(line)
                    if m:
                        cur = {"title": m.group(1), "bullets": []}
                        sections.append(cur)
                        continue
                    if cur is None:
                        head.append(line)  # 日期节标题下的游离内容（备注等）保留
                        continue
                    if is_new_bullet:
                        item = line[2:].strip()
                        # 同文重复条目按「块序对齐 id 序号」核销（4a24ddf3eab1）：
                        # 第 k 个同文块只对位收集序第 k 个 id，且该 id 在
                        # resolved 清单才删除——判哪条删哪条，仅判后一条时
                        # 前一同文块保留；同文块数与条目收集数漂移（并发编辑）
                        # 时越界不删，留待末尾 skipped WARNING 兜底
                        key = (date, cur["title"], item)
                        occurrence[key] = occurrence.get(key, 0) + 1
                        same_key = match_key.get(key) or []
                        ord_idx = occurrence[key]
                        eid = (
                            same_key[ord_idx - 1]
                            if ord_idx <= len(same_key)
                            and same_key[ord_idx - 1] in targets
                            else None
                        )
                        if eid:
                            matched_ids.add(eid)
                            skip_block = True  # 命中快照 → 整块移除
                            continue
                        pending = [line]
                        continue
                    if line.strip():
                        # 游离行按原位置附着所在小节（code-review item
                        # 887f130a16ae）：作为独立块随该小节原位回写，不再
                        # 挪到日期节尾部丢失从属关系
                        cur["bullets"].append([line])
                    # 空行不落盘：重组按 2026-09-08 格式（条目间空行）结构化补
                if pending is not None and cur is not None:
                    cur["bullets"].append(pending)
                kept = [s for s in sections if s["bullets"]]
                if not kept and not any(l.strip() for l in head):
                    continue  # 小节全空且无游离内容 → 日期节整体剔除
                out: List[str] = []
                out.extend(head)
                for s in kept:
                    out.append(f"### {s['title']}")
                    for blk in s["bullets"]:
                        out.extend(blk)  # 保留块/游离行块逐字回写（含续行）
                        out.append("")  # 条目间空行（2026-09-08 格式）
                new_blocks.append((date, out))
            skipped = [eid for eid in sorted(targets) if eid not in matched_ids]
            if skipped:
                self.logger.warning(
                    "self_review",
                    f"闭环移除跳过 {len(skipped)} 条（快照不匹配或日期节已不存在）: "
                    + ", ".join(skipped),
                )
            if not matched_ids:
                return []  # 无实际移除 → 文件不动
            parts: List[str] = []
            if any(l.strip() for l in preamble):
                parts.append("\n".join(preamble).strip("\n"))
            for date, body in new_blocks:
                parts.append(f"## {date}\n\n" + "\n".join(body).strip("\n"))
            try:
                _atomic_write_text(todo, "\n\n".join(parts) + "\n")
            except OSError as e:
                self.logger.warning("self_review", f"闭环移除写回 todo.md 失败: {e}")
                return []
            return [{"id": eid, "reason": targets[eid]} for eid in sorted(matched_ids)]

        return with_file_lock(todo, _do)

    def _apply_todo_update(
        self,
        today: str,
        result,
        entries: List[Dict[str, str]],
        todo_head_restore: Optional[bool] = None,
    ) -> Tuple[Path, bool]:
        """闭环移除 + 结构化追加（同一次执行，同一 commit 内留痕）。

        返回 (todo.md 路径, 是否实际落了当日节)（code-review item
        ae2079961372：真追加与当日节撞车跳过可分辨）。
        """
        resolved = getattr(result, "resolved", None) or []
        removed = self._remove_resolved(entries, resolved, todo_head_restore=todo_head_restore)
        if removed:
            detail = "；".join(f"{r['id']}（{r['reason'][:60]}）" for r in removed)
            self.logger.info("self_review", f"闭环移除 {len(removed)} 条: {detail}")
        return self._append_todo(today, result, todo_head_restore=todo_head_restore)

    # ── todo.md 结构化追加（spec「todo.md 结构化追加」） ────────

    @staticmethod
    def _render_entry_lines(item) -> List[str]:
        """单条目 → 渲染行列表（2026-09-08 用户改版：短标题 + 嵌套明细）。

        dict 条目（结构化契约 {title, impact, evidence, analysis?, suggestion}）
        渲染为「- **标题**」+ 嵌套「  - 影响：…／  - 证据：…／  - 调查评估：…／
        - 建议：…」bullet 块；title 缺省省略标题行、首个非空字段升格为块首「- 」行（code-review item
        9e5292d5a543：纯缩进块不进闭环收集，台账永久残留），空字段
        跳行；str 条目先经 dict-repr 抢救（_rescue_structured_entry，旧解析
        层产物兼容），未命中则按旧行内格式单行透传。空渲染返回 []。条目间
        空行由 _append_todo 负责（同小节块间 join 空行）。含换行的值续行
        统一加两空格缩进、空行丢弃（条目块保持「- 」行 + 缩进续行的封闭
        形态，供闭环移除的块解析正确消费）。
        """
        if isinstance(item, str):
            item = _rescue_structured_entry(item) or item
        if isinstance(item, dict):
            lines: List[str] = []
            # 换行转义：裸换行会把续行落在行首（无缩进），_remove_resolved
            # 的块解析把行首无缩进非空行视为块结束 → 多行值被撕成孤儿行、
            # 破坏闭环移除的整块匹配，故续行统一加两空格缩进（空行丢弃）。
            title = " ".join(str(item.get("title") or "").splitlines()).strip()
            if title:
                lines.append(f"- **{title}**")
            # 无标题条目（code-review item 9e5292d5a543）：首个非空字段升
            # 格为块首「- 」行——否则整块首行是缩进续行形态，
            # _collect_recent_entries 只收集「- 」行，条目进不了闭环判定清单、
            # _remove_resolved 永不命中，台账永久残留。仅首个非空字段升格，
            # 其余字段保持「  - 」缩进（同一逻辑条目不被撕成多个闭环条目）。
            is_first_field = not title
            for label, key in _FIELD_LABELS:
                val = str(item.get(key) or "").strip()
                if not val:
                    continue
                val_lines = [ln for ln in val.splitlines() if ln.strip()]
                if is_first_field:
                    lines.append(f"- {label}：{val_lines[0]}")
                    is_first_field = False
                else:
                    lines.append(f"  - {label}：{val_lines[0]}")
                lines.extend(f"  {ln}" for ln in val_lines[1:])
            return lines
        item_str = str(item).strip()
        if not item_str:
            return []
        str_lines = [ln for ln in item_str.splitlines() if ln.strip()]
        return [f"- {str_lines[0]}"] + [f"  {ln}" for ln in str_lines[1:]]

    def _append_todo(
        self, date_str: str, result, todo_head_restore: Optional[bool] = None
    ) -> Tuple[Path, bool]:
        """把自省结果按固定结构追加到 .fenix/todo.md（首次写入创建文件）。

        结构：``## YYYY-MM-DD`` 分节 + 「浪费」「失误」「可改进」三个小节。
        结构化条目每条渲染为「短标题 + 嵌套明细」bullet 块（2026-09-08 用户
        改版），同小节条目块之间空行（markdown 松列表）；字符串条目单行透传
        （历史格式兼容）。历史分节不变（追加在尾部）。返回 (todo.md 路径,
        是否实际落了当日节)；当日节已存在（状态文件丢失重跑）跳过追加时
        appended=False（code-review item ae2079961372：供完成日志与调用方
        分辨真追加与撞车跳过）。
        """
        todo = self.project_root / ".fenix" / "todo.md"
        if todo_head_restore is None:
            todo_head_restore = self._todo_head_restore_enabled()
        sections: List[str] = []
        for title, items in (
            ("浪费", result.waste or []),
            ("失误", result.mistakes or []),
            ("可改进", result.improvements or []),
        ):
            sections.append(f"### {title}")
            blocks = []
            for item in items or []:
                entry_lines = self._render_entry_lines(item)
                if entry_lines:
                    blocks.append("\n".join(entry_lines))
            if blocks:
                sections.append("\n\n".join(blocks))
            else:
                sections.append(f"- {_EMPTY_MARKER}")
            sections.append("")
        block = "\n".join(sections).rstrip()
        content = f"## {date_str}\n\n{block}\n"

        # 读-改-写整段置于 todo.md 同一把 flock 内：自进化标记回写
        # （core.evolution.write_todo_marker）是 todo.md 的第二个写入者，
        # 不加锁时先读后写会用陈旧副本覆盖掉刚落下的处理标记。
        from core.fs_utils import with_file_lock  # noqa: PLC0415 —— 与 evolution 共用同一把锁

        appended = False

        def _do() -> None:
            nonlocal appended
            # 空文件/缺失而 HEAD 版非空时自 HEAD 恢复基线（回写前自愈，
            # 与 _skip_review 同口径）；读异常按空串回退
            existing = _load_existing_with_head_rescue(
                todo, self.project_root, todo_head_restore, self.logger
            )
            if existing is None:
                return  # 读失败（助手已 WARNING 留痕）→ 放弃本次追加回写
            # 与 _skip_review 同防护：当日节已存在（状态文件丢失重跑）不重复
            # 追加，否则重复日期节使同小节条目 id（日期#小节#序号）撞车，
            # 闭环移除按 id 匹配产生歧义。
            if _has_todo_date_section(existing, date_str):
                self.logger.warning("self_review", f"{date_str}: todo.md 当日节已存在，跳过追加")
                return
            if existing and existing.strip():
                # 尾部换行归一（code-review item 9b48bcc5f1c6，与 _skip_review
                # 同式）：existing 以单个换行收尾时直拼会产生两个空行。
                body = existing.rstrip("\n") + "\n\n" + content
            else:
                body = content
            todo.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(todo, body)
            appended = True

        with_file_lock(todo, _do)
        return todo, appended

    def _commit_todo(self, date_str: str) -> bool:
        """git add（仅 todo.md）→ commit → push；push 失败降级 WARNING。

        D4：worktree 从 main 分出，未提交文件对后续 agent 不可见——「新 agent
        据此提出 spec」要求条目入库。提交仅含 todo.md 路径。push 失败降级
        WARNING（与归档自动提交同策略，不影响下次追加）。返回是否完成 commit。

        push 前经 ``core.evolution._git_has_remote`` 探测 remote（两车道共用
        探测助手，evo-fix-evolution-push-remote-probe-skip）：零 remote 记
        DEBUG（含项目根路径）跳过 push，commit 语义不变。本车道每日至多一次
        push，无刷屏面，不做聚合告警（design 规定聚合仅 evolution 车道）。
        """
        git = ["git", "-C", str(self.project_root)]
        try:
            add = subprocess.run(
                git + ["add", "--", ".fenix/todo.md"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            self.logger.warning("self_review", f"git add todo.md 失败: {e}")
            return False
        if add.returncode != 0:
            self.logger.warning("self_review", f"git add todo.md 失败: {add.stderr.strip()[:200]}")
            return False
        try:
            # pathspec 限定（-- .fenix/todo.md）：只提交 todo.md 自身的暂存
            # 变更，索引里并发暂存的其他内容（merge-back、交付物守卫等自动化
            # 产物）不被本提交带走并随 push 外泄；_skip_review 占位提交同此防护。
            commit = subprocess.run(
                git
                + [
                    "commit",
                    "-m",
                    f"[fenix] daily self-review: {date_str}",
                    "--",
                    ".fenix/todo.md",
                ],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            self.logger.warning("self_review", f"git commit todo.md 失败: {e}")
            return False
        if commit.returncode != 0:
            # 分流：「nothing to commit」（无变更可提交，内容重复等）为良性
            # 记 info；其余（index.lock 争用、hook 拒绝、身份未配置等真实
            # 失败）不可与良性混同，记 WARNING 并带输出摘要（与 push 失败同口径）。
            output = f"{commit.stdout.strip()}\n{commit.stderr.strip()}".strip()
            if "nothing to commit" in output:
                self.logger.info(
                    "self_review",
                    f"git commit todo.md 未产生提交: {output[:200]}",
                )
            else:
                self.logger.warning(
                    "self_review",
                    f"git commit todo.md 失败: {output[:200]}",
                )
            return False
        # push 前探测 remote（与 evolution 车道共用探测助手）：零 remote 仓
        # push 结构性必败（fatal: No configured push destination.），跳过
        # push 记 DEBUG（含项目根路径），commit 语义不变。延迟导入避免模块
        # 环（knowledge_backfill 复用 _commit_todo_marker 同先例）。
        from core.evolution import _git_has_remote  # noqa: PLC0415

        if not _git_has_remote(git):
            self.logger.debug(
                "self_review", f"零 remote，跳过 push: {self.project_root}"
            )
            return True
        try:
            push = subprocess.run(
                git + ["push"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            self.logger.warning(
                "self_review",
                f"git push 失败（降级 WARNING）: {self.project_root}: {e}",
            )
            return True
        if push.returncode != 0:
            self.logger.warning(
                "self_review",
                f"git push 失败（降级 WARNING，commit 已产生）: "
                # stderr 尾部（[-200:]）：尾部保留最终 fatal 行，失败可逐条归仓
                f"{self.project_root}: {push.stderr.strip()[-200:]}",
            )
        return True

    # ── 状态文件（.fenix/self_review_state.json） ──────────────

    def _state_path(self) -> Path:
        return self.project_root / ".fenix" / STATE_FILE

    def _load_state(self, degraded_out: Optional[List[str]] = None) -> dict:
        path = self._state_path()
        try:
            # errors="replace"：磁盘损坏/手改产生的非法字节按同文件其他读取
            # 惯例容忍，避免 UnicodeDecodeError 逃逸到防风暴守卫之外（当日
            # last_run_date 写不进去 → 巡检每轮重试风暴）。
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except FileNotFoundError:
            # 状态文件缺失＝原本就无状态（首跑/已清理），属「原本就无锚点」
            # 良性形态，不记 degraded_out（code-review item 1312883c52e6：
            # 调用方据此区分「原本就无锚点」与「回读失败」两种形态）。
            return {}
        except (OSError, json.JSONDecodeError, MemoryError, RecursionError) as e:
            # 读失败出参（degraded_out 范式同 code_review._read_items_unlocked）：
            # IO 故障/JSON 损坏属真实回读失败，报给调用方留痕。MemoryError/
            # RecursionError 并入（code-review item 2b3596f5c70b）：深层嵌套等
            # 畸形 JSON 可使 json.loads 抛出（json 模块文档明示，捕获面同
            # _rescue_structured_entry）；check_and_run 在顶层兜底 try 之前
            # 消费状态回读，不降级则异常直接上穿 admin_monitor 巡检轮。
            if degraded_out is not None:
                degraded_out.append(f"{type(e).__name__}: {e}")
            return {}
        if isinstance(data, dict):
            return data
        # 合法 JSON 但顶层非对象（item ff3a29fa67d7）：外部写坏成数组/字符串/
        # 数字等形态。静默按首跑处置会让 last_run_date 丢失（同日防重失效，
        # 巡检每轮重触发完整自省）、增量窗口静默回退 24h——留痕口径对齐上方
        # except 分支（「锚点回退必须留痕」纪律），复用调用方既有 WARNING 通道。
        if degraded_out is not None:
            degraded_out.append(f"TypeError: 状态文件顶层非对象: {type(data).__name__}")
        return {}

    def _load_last_run_at(
        self, degraded_out: Optional[List[str]] = None
    ) -> Optional[datetime]:
        """状态文件 last_run_at → aware datetime；缺失/畸形返回 None。

        仅作增量窗口锚点使用（2026-09-08 起）；同日防重复由 last_run_date
        承担。旧格式状态文件（仅 last_run_date）返回 None → 回退 24h 窗口。
        degraded_out（code-review item 1312883c52e6）：传列表则状态文件回读
        失败（IO 故障/JSON 损坏，文件缺失不算）时报入，供调用方区分
        「原本就无锚点」与「回读失败」；raw 是字符串但内容非法（手改/外部
        写手损坏，JSON 本身合法）或非字符串形态（epoch 整数等，item
        5239633ca980）同样报入（code-review item 47db622f27e7）
        ——该形态窗口同样静默回退 24h，不留痕则真实锚点在数日前时
        [真实锚点, 24h 前] 区间的窗口内容当日不被审查且无任何 WARNING。
        """
        state_degraded: List[str] = []
        raw = self._load_state(degraded_out=state_degraded).get("last_run_at")
        if degraded_out is not None:
            degraded_out.extend(state_degraded)
        if raw is None or (isinstance(raw, str) and not raw):
            # 字段缺失/空 str＝原本就无锚点（首跑/旧格式状态文件），良性形态
            return None
        if not isinstance(raw, str):
            # 非 str 脏值（code-review item 5239633ca980）：手改/外部写手可能
            # 把 last_run_at 落成 epoch 整数等形态，窗口同样静默回退 24h——
            # 留痕口径对齐下方 str 形态脏值（47db622f27e7），否则真实锚点在
            # 数日前时 [真实锚点, 24h 前] 区间的窗口内容当日不被审查且无任何
            # WARNING。repr 截断同下（防超长脏值刷屏）。
            if degraded_out is not None:
                degraded_out.append(
                    f"TypeError: last_run_at 非字符串值"
                    f"({type(raw).__name__}): {repr(raw)[:120]}"
                )
            return None
        parsed = _iso_to_aware_dt(raw)
        if parsed is None:
            # 留痕口径同 _load_state（"{类型}: {详情}"），截断防超长脏值刷屏；
            # 调用方（check_and_run / _save_state 失败路径）复用既有 WARNING
            # 通道消费 degraded_out，本函数不再单独记日志。
            if degraded_out is not None:
                degraded_out.append(
                    f"ValueError: last_run_at 值无法解析为时间戳: {raw[:120]!r}"
                )
        return parsed

    def _save_state(
        self, date_str: str, advance_anchor: bool = True, anchor_at: Optional[datetime] = None
    ) -> None:
        """记录执行日（last_run_date，同日防重复判定基准）与执行时刻。

        last_run_at 保留写入：下次执行的增量窗口锚点（数据聚合与活动判定
        从该时刻起算）；调度防重复只看 last_run_date。

        advance_anchor=False（失败路径专用，code-review item b1a753feeac8）：
        保留原 last_run_at 不前移——本次窗口 [旧锚点, now] 内容已聚合但未
        产出回顾，锚点不动使这些内容次日仍落在增量窗口内被真正覆盖；原
        锚点缺失（首跑/旧格式状态文件）时省略该字段，读端回退 24h 窗口
        口径不变。

        anchor_at（code-review item af4335da489a）：advance_anchor=True 时
        显式指定锚点时刻——成功与零活动跳过路径（item fdd9e74d2a55）传本次
        聚合冻结的 window_end，使相邻两轮增量窗口无缝衔接（自省执行期间落地
        的活动不被挤出下轮窗口）；None 时维持取 _save_state 调用时刻的既有
        口径。锚点单调性保护（code-review item abbf8a48c214）：待写锚点早于
        磁盘 last_run_at（时钟回拨/状态文件未来值异常）时保留原 last_run_at
        并记 WARNING，增量锚点不回退——正常路径原锚点 ≤ 新锚点恒成立，守卫
        为零开销旁路。
        """
        path = self._state_path()
        try:
            if advance_anchor:
                effective = anchor_at if anchor_at is not None else now_utc()
                prev = self._load_last_run_at()
                if prev is not None and effective < prev:
                    self.logger.warning(
                        "self_review",
                        "增量窗口锚点回退被拦截（last_run_at 晚于本次待写锚点，"
                        "视为时钟回拨/状态文件异常），保留原锚点: "
                        f"原={to_storage(prev)} 待写={to_storage(effective)}",
                    )
                    effective = prev
                anchor: Optional[str] = to_storage(effective)
            else:
                # 回读留痕（code-review item 1312883c52e6）：区分「原本就无
                # 锚点」（首跑/旧格式状态文件，良性，口径不变）与「回读失败」
                # （IO 故障/状态文件损坏——锚点将整体省略、增量窗口静默回退
                # 24h，实际锚点在数日前时中间各日的窗口内容将不被后续自省
                # 覆盖）。后者记 WARNING 带异常信息后仍继续既有写路径（当日
                # last_run_date 防重复必须落盘，防风暴优先）。
                anchor_degraded: List[str] = []
                prev = self._load_last_run_at(degraded_out=anchor_degraded)
                if prev is not None:
                    anchor = to_storage(prev)
                else:
                    if anchor_degraded:
                        self.logger.warning(
                            "self_review",
                            "advance_anchor=False 回读 last_run_at 失败，本次状态"
                            "覆写将省略 last_run_at（增量窗口回退 24h 口径）: "
                            f"{anchor_degraded[0]}",
                        )
                    anchor = None
            state: Dict[str, str] = {"last_run_date": date_str}
            if anchor is not None:
                state["last_run_at"] = anchor
            state["updated_at"] = to_storage(now_utc())
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(
                path,
                json.dumps(state, ensure_ascii=False, indent=2),
            )
        except OSError as e:
            # 写盘失败同样置位内存级当日标记（code-review item bff315ccd916）：
            # last_run_date 未落盘时磁盘判重失效，无此兜底巡检每轮会重新通过
            # already_ran_today 判定并重触发完整自省（六源聚合 + self-review
            # run，失败风暴烧 token）。
            SelfReviewScheduler._mem_ran_today[str(self.project_root)] = date_str
            self.logger.error("self_review", f"状态文件写入失败: {e}")

    # ── 失败处理（design D5：静默降级为告警，24h 内不重试） ───────

    def _record_failure_alert(
        self,
        message: str,
        *,
        salvage_path: str = "",
        run_id: str = "",
    ) -> None:
        """自省失败记 admin WARNING 告警（含原因）。

        warning 级不进人工待处理队列（与 token_budget 告警同策略：写入即标记
        handled，仅留历史记录），避免自省失败刷屏人工队列。

        ``salvage_path`` 非空时（evo-add-run-terminal-artifact-salvage）表示
        本轮回顾产物已产出但未被采纳、框架已保全为 ``<out>.failed`` 副本：
        告警 description/evidence/recommended_action 附「产物已产出未采纳」
        标记、副本路径与读取指引。捞回由人工/处置通道显式触发，本告警不
        自动采纳，也不新增推送通道。
        """
        description = f"每日自省失败：{message}"
        evidence = f"date={local_today_str()}"
        # code-review item 1117a2f63c9f：删除状态文件的当日重试通道仅对状态
        # 文件写盘成功的失败形态生效；写盘失败形态（bff315ccd916 兜底置位的
        # 类级内存当日标记）下删除文件不解除该标记，须重启 daemon 进程才能
        # 当日重试——文案补充该边界，避免运维指引在该失败形态下静默失效。
        recommended_action = (
            "次日 run_at 后自然重试；如需当日立即重试，删除 "
            ".fenix/self_review_state.json 后等下一轮巡检"
            "（该通道仅当状态文件写盘成功时有效；若失败源于"
            "状态文件写盘失败，进程级当日内存标记仍在，删除"
            "文件不解除，须重启 daemon 进程后方可当日重试）"
        )
        if salvage_path:
            description = (
                f"每日自省失败（产物已产出未采纳）：{message}；"
                f"保全副本 {salvage_path}"
            )
            evidence = (
                f"date={local_today_str()}; salvage_path={salvage_path}"
                + (f"; run_id={run_id}" if run_id else "")
            )
            recommended_action = (
                "本轮回顾产物已写盘但未采纳（未写 todo、未推进锚点）。"
                f"如需捞回，直接读取保全副本 {salvage_path}，"
                "按人工/处置通道显式采纳（框架不自动重放）。"
                + recommended_action
            )
        try:
            from .admin_store import ESCALATION

            rec = self.store.append(
                {
                    "kind": ESCALATION,
                    "signal_type": "self_review_failed",
                    "spec": None,
                    "severity": "warning",
                    "description": description,
                    "evidence": evidence,
                    "recommended_action": recommended_action,
                }
            )
            # code-review item a0a2041358c8：append 被下限保护拒写时返回
            # None 且记录未落盘（admin_store.append 契约），对齐
            # _record_phantom_failure_alert 的 written = rec is not None
            # 口径——未落地不尝试 mark_handled（旧代码对 None 取 rec["id"]
            # 抛 TypeError 落入 handled 失败分支，打出的「已写入但标记失败」
            # 文案与事实相反，误导人工核对方向）。
            if rec is None:
                self.logger.warning(
                    "self_review",
                    "失败告警写入被拒（admin_store 下限保护），告警未落盘",
                )
            else:
                try:
                    self.store.mark_handled(rec["id"])
                except Exception as e:
                    # code-review item 7da1db317e22：告警已写入但 handled
                    # 标记失败（如 admin_store 落盘瞬时故障）时不再静默吞掉
                    # ——该条会以未处理状态滞留人工队列并混入下一轮自省摘要
                    # 第 3 节的 unhandled 明细，留 WARNING 供人工核对（此处
                    # 不重试，防失败风暴放大）。
                    self.logger.warning(
                        "self_review",
                        f"失败告警已写入但 handled 标记失败"
                        f"（id={rec.get('id')}），需人工核对: {e}",
                    )
        except Exception as e:
            self.logger.error("self_review", f"失败告警落盘失败: {e}")
        self.logger.warning("self_review", f"每日自省失败：{message}")
