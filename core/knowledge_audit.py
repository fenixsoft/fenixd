"""周期 audit 淘汰车道（add-knowledge-atlas-maintenance D2）。

每日一次（自然日语义，同自然日防重，对齐自省/回归调度先例）对真相源
``spec/knowledge/`` 全量体检五类病灶，分级处置：

- **机械项**（悬空溯源行、格式违规、ADR index 状态错位）确定性脚本直修直提交
  ``[fenix] knowledge: audit fix <摘要>``；
- **语义项**（矛盾、跨页重复）MUST NOT 脚本改写——转定向蒸馏 run（``audit.md``
  提示词）读两处冲突上下文后按增量蒸馏契约重写，允许「判无矛盾」零改动收场；
  重写失败登记 todo.md；
- **报告项**（超 150 行硬顶、ADR supersede 链断裂、ADR 目录未提交改动、单页/ADR
  文件不可读盘面已变）进体检报告
  待人工。报告落 ``.fenix/knowledge_audit_report.md``，含规模趋势：总行数相对
  上次体检增长超 +10% 显式标「需精简」并给候选页清单。
- **病灶⑥锚点悬空**（add-knowledge-anchor-lint-and-prune 1.5）：能力页
  「代码锚点」段内悬空路径与行号形态违例，消费
  ``core.knowledge.check_anchor_references`` 进报告「待人工」档并逐页登记
  ``.fenix/todo.md`` 跟踪行（evo-knowledge-audit-pending-consumption 2.1，
  与行数硬顶同批登记）——不入 validate_knowledge 硬门（防一处陈旧锚点阻塞
  全树折叠校验）、不机械自删（修复需语义判断，删除丢信息）。

挂载：``fenixd.py`` 主循环 300s 周期检查点调 ``knowledge_daily_check``（与自动
归档同款挂载）；门控 ``knowledge.audit_enabled``
（core/config.py get_knowledge_lane_config，缺省 True）。
（2026-09-29 graphify 关系图生成车道已取消下线：graph_enabled 键、run_graph
车道与 /api/knowledge/graph 下发端点一并移除，存量 graph/ 产物保留不清理。）
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

from core.config import ConfigLoader
from core.knowledge_backfill import (
    append_todo_line,
    atomic_write_text,
    # re-export：本文件虽未直接调用，但测试替身与外部调用方以
    # ka.commit_pathspec 属性引用（code-review 6a2085a486ca 曾按「文件内
    # 无引用」误删，提交路径 AttributeError 被消费段 fail-open 吞掉后回归）
    commit_pathspec,
    default_spawn,
    discard_paths,
    knowledge_dirty_files,
    knowledge_dirty_files_or_none,
    knowledge_distill_lock,
    load_knowledge_core,
    null_logger,
    resolve_commit,
    safe_validate,
    scale_stats,
    upsert_todo_line,
    validate_with_repair,
)
from core.timelib import parse_ts
from datetime import timedelta

# ── 常量 ─────────────────────────────────────────────────────────────────

REPORT_RELPATH = ".fenix/knowledge_audit_report.md"
STATE_RELPATH = ".fenix/knowledge_audit_state.json"
# escalated 聚合提醒降频节拍状态键（evo-knowledge-audit-reminder-frequency-
# decay 设计「状态存储」）：与既有 last_audit_date / last_scale 同文件共存，
# 写侧持 _state_write_lock 回读合并、只改本组三键不覆盖他人快照。键缺失/类型
# 损坏一律按「无历史」处理走向本轮应拍，不静默抑制提醒。
STATE_KEY_ESCALATED_REMINDED = "last_escalated_reminded_date"
STATE_KEY_ESCALATED_FP_SET = "last_escalated_fingerprint_set"
STATE_KEY_ESCALATED_CONSUMED = "last_escalated_consumed_date"
# 疑点台账（add-knowledge-audit-finding-ledger）：语义疑点判定历史与状态，
# 指纹为键、原子写；no-conflict 豁免 / 同批去重 / 升级待人工都以此为准据。
FINDINGS_RELPATH = ".fenix/knowledge_audit_findings.json"
PROMPT_PATH = Path(__file__).parent.parent / "agents" / "knowledge-audit.md"
KNOWLEDGE_DIR = "spec/knowledge"
# 知识候选区（add-knowledge-inbox-pipeline 1.2/6.1）：扫描豁免与积压检测用。
# 与 core.knowledge.INBOX_DIRNAME / INBOX_DONE_PREFIX 同值——audit 车道须在
# core.knowledge 缺席时降级装载（load_knowledge_core 守卫），不能模块级硬
# 导入，故按本文件 _GIT_ANCHOR_RE 先例持同值副本、单源在 core.knowledge。
INBOX_DIRNAME = "_inbox"
INBOX_DONE_PREFIX = "spec/knowledge/_inbox/done/"

# 单页 150 行硬顶（前置 SPEC 目录契约定稿，本车道只消费）
LINE_CAP = 150
# 规模趋势「需精简」阈值：总行数相对上次体检增长超 +10%
GROWTH_FLAG_RATIO = 0.10
# 语义项单轮转写 run 数上限（误报进 run 由 LLM 终判，但需封顶控成本）；
# 超出部分不静默丢弃，由 run_audit 转入体检报告待人工明细留痕
MAX_SEMANTIC_RUNS = 10

# escalated 超龄注记阈值天数（add-knowledge-audit-escalation-consumption 2.1，
# 缺省 7）：escalated 挂起超过该天数即对涉事知识页顶部写 disputed 机器可读
# 注记；knowledge.escalated_stale_days 可覆盖。缺省值与非法值回退的唯一事实
# 来源是 core/config.py 的 ConfigLoader.get_knowledge_lane_config（白名单解析，
# 非法值回退缺省 7）——此处不设本文件常量，避免两处 7 单侧修改静默漂移。
# 人工仲裁清单（本 SPEC 2.2：人工仲裁唯一入口）。.fenix/ 整体 gitignore
# （仅 todo.md/verify.yaml/config.template.yaml 白名单入库），人工本地裁决
# 不入库；条目形态 {fingerprint, decision, decided_at, note}。
# 白名单入库意图由 stray_wip 白名单脱落巡检机械核查（evo-whitelist-tracked-
# patrol 2.2：whitelist_untracked 信号，core/worktree_manager/stray_wip.py）
# ——被 ! 规则放行却不在 git 索引中即发 major 告警，「白名单应入库」约定与
# 执行机制互为引用，后来者可从任一侧找到另一侧。
ARBITRATION_RELPATH = ".fenix/knowledge_audit_arbitration.json"
# 仲裁决定合法值：no-conflict / false-positive → 判无矛盾语义、fixed → 纠偏
# 语义。消费段删条目即恢复自动复核（条目缺席，无豁免键留存），判定与 note
# 落状态文件 arbitration_history 留痕。
ARBITRATION_DECISIONS = ("fixed", "no-conflict", "false-positive")
# 跳过条目已告警键集合在状态文件里的封顶（同 arbitration_history 的 50 条
# 容量口径）：超限按规范化键字符串的字典序裁剪、淘汰与入集时间无关（键为
# JSON 串不带时间戳，「最旧先出」不可实现），被裁键容量回绕后同条目恢复
# 一次 WARNING，属可接受的降噪退化，集合不无界膨胀。
ARBITRATION_WARNED_CAP = 50
# todo.md 升级登记聚合行固定前缀（同前缀替换不追加，1.3）与历史逐条行前缀
# （首跑 upsert 一并替换清理）
TODO_ESCALATED_AGG_PREFIX = "audit 疑点升级待人工（聚合）"
TODO_ESCALATED_LEGACY_PREFIX = "audit 疑点升级待人工："
# todo.md 待人工发现逐页登记行固定前缀段（evo-knowledge-audit-pending-
# consumption 2.1）：行前缀指纹 = 本段 + 「：」 + 页面 rel + 「：」。与上方
# 两个 escalated 前缀不构成前缀关系（「audit 待」≠「audit 疑」），upsert /
# 清理互不误伤 escalated 聚合行。
TODO_PENDING_PAGE_PREFIX = "audit 待人工发现"
# disputed 注记解析（2.1）：不含 knowledge: 前缀——parse_marker/_MARKER_RE
# 取首个 knowledge: 匹配，disputed 前缀天然不冲突（不劫持 marker 解析）。
# DOTALL 容跨行书写（同 _MARKER_RE 口径，code-review 1a7a401d44d6）：注记
# 契约允许多行形态，逐行 search 永远漏配——同步段必须全文级定位（见
# _sync_disputed_annotations）。
_DISPUTED_RE = re.compile(r"<!--\s*disputed:\s*(.*?)-->", re.DOTALL)

_MARKER_RE = re.compile(r"<!--\s*knowledge:\s*(.*?)-->", re.DOTALL)
# 史前锚点形态（与 core.knowledge._GIT_ANCHOR_RE 同一定义，单一来源在该处；
# _scan_pages 无 core 语境，扫描侧只做形态校验，起始 ref 解析仍归校验器）
_GIT_ANCHOR_RE = re.compile(r"^git:([0-9a-f]{7,40})-\.\.(\d{4}-\d{2}-\d{2})$")
_ARCHIVE_REF_RE = re.compile(r"spec/archive/([A-Za-z0-9._-]+)")
# 示例语境剔除（code-review 496c1d338c25，与 core.knowledge._check_links
# 648908c58646 同款两步口径）：悬空溯源行扫描前先剔除 ``` 围栏代码块与行内
# 代码 span——能力页/导航页正文以「格式示例」形态给出的归档名不参与悬空
# 判定，否则被判悬空溯源、_apply_mechanical 整行删除并随 audit fix 自动
# 提交，误删内容只能靠 git 历史找回。
_FENCED_BLOCK_RE = re.compile(r"```.*?```", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_ADR_NAME_RE = re.compile(r"ADR-(\d{3})")
_STATUS_WORD_RE = re.compile(r"\b(accepted|superseded|retired)\b", re.IGNORECASE)


# ── 状态文件（自然日防重 + 规模趋势基线） ────────────────────────────────


def _read_state(project_root: Path) -> dict:
    path = Path(project_root) / STATE_RELPATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        # RecursionError 非 ValueError 子类（RuntimeError 系）：手工编辑的状态
        # 文件含数千层嵌套结构时 json 解析递归爆栈，同样按空状态 fail-open——
        # 本函数在 knowledge_daily_check 裸调，异常穿出车道令日戳不落盘、当日
        # 每个 300s 检查点整轮重试失败刷屏（对齐 core.knowledge.
        # _read_pending_ledger 的手编文件防御口径，code-review 9f4af11dea82）。
        return {}


def _write_state(project_root: Path, state: dict) -> None:
    atomic_write_text(
        Path(project_root) / STATE_RELPATH,
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
    )


@contextmanager
def _file_write_lock(project_root: Path, filename: str):
    """``.fenix/<filename>`` 锁文件上的进程间互斥（flock）工厂。

    各车道文件（state / findings / arbitration）的读改写窗口共用同一锁实现：
    atomic_write_text 只保证单次写不撕裂，不保证读改写原子性，写方一律持锁
    重读盘上状态合并后再回写。锁文件自身无内容语义；各锁的竞态背景说明留在
    调用侧包装函数的 docstring。
    """

    from core.fs_utils import flock_exclusive, flock_release

    lock_dir = Path(project_root) / ".fenix"
    lock_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_dir / filename, os.O_RDWR | os.O_CREAT, 0o644)
    fh = os.fdopen(fd, "r+")  # noqa: SIM115 — 生命周期=with
    try:
        flock_exclusive(fh.fileno())
        yield
    finally:
        try:
            flock_release(fh.fileno())
        finally:
            fh.close()


@contextmanager
def _state_write_lock(project_root: Path):
    """状态文件读改写窗口的进程间互斥（flock，``.fenix/knowledge_audit_state.lock``）。

    同 _findings_write_lock 口径：daemon 与 dashboard --serve 两进程并发收尾
    （消费段写 arbitration_history / run_audit 写 last_scale / daily_check 写
    last_audit_date）时各持开局快照，后写者会用旧内存 state 整体覆盖先写者
    刚落盘的键：丢 last_audit_date 当日体检重复跑（语义 run 成本翻倍），丢
    arbitration_history 违反裁决事后可审计追溯。锁实现走 _file_write_lock
    单点口径。
    """
    with _file_write_lock(project_root, "knowledge_audit_state.lock"):
        yield


def _today() -> str:
    return time.strftime("%Y-%m-%d")


# ── 疑点台账（add-knowledge-audit-finding-ledger） ────────────────────────

# 条目状态五态（词表以此注释为文档，各读写处按字面量比较，不设独立常量）：
# suspected（复核中/待复核）→ exempt（no-conflict 且两页内容未变，初筛跳派）
# / fixed（重写提交纠偏）；superseded-in-batch（同批快照滞后重复，跳过）；
# escalated（连续两轮复核无确定性判定，挂起等人工——终态，人工删除台账条目
# 即消费清除，无自动恢复）。


def _load_findings_ledger(project_root: Path) -> dict:
    """读疑点台账（指纹 → 条目 dict）。缺失/损坏 fail-open 空台账。"""
    path = Path(project_root) / FINDINGS_RELPATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        # 同 _read_state 口径：手编台账深嵌套 json 解析递归爆栈按空台账
        # fail-open，不令 run_audit 语义循环整轮反复失败。
        return {}


@contextmanager
def _findings_write_lock(project_root: Path):
    """疑点台账读改写窗口的进程间互斥（flock，``.fenix/knowledge_audit_findings.lock``）。

    daemon 与 dashboard --serve 两进程同日竞跑体检收尾时各持开局快照，后写者
    会用旧内存台账整体覆盖先写者刚落盘的 verdict 与 page_hashes——no-conflict
    豁免键随之丢失、疑点被重复派发转写 run（code-review e13450339289，对齐
    BackfillLedger.save 的处置）。锁实现走 _file_write_lock 单点口径。
    """
    with _file_write_lock(project_root, "knowledge_audit_findings.lock"):
        yield


def _has_verdicts(entry: dict) -> bool:
    """条目是否已带确定性裁决（verdicts 非空列表）；形态损坏按无裁决计。"""
    verdicts = entry.get("verdicts")
    return isinstance(verdicts, list) and bool(verdicts)


def _save_findings_ledger(
    project_root: Path,
    ledger: dict,
    deleted_fingerprints: Optional[set[str]] = None,
    own_fingerprints: Optional[set[str]] = None,
) -> None:
    """疑点台账回写（持进程间文件锁 + 按指纹合并，对齐 BackfillLedger.save）。

    持锁重读盘上最新台账按指纹合并：仅一方持有的指纹直接纳入，两方都有的
    指纹取 ``updated_at`` 较新的一方（仅日期粒度，同日平手仅在「盘上已带
    裁决而本方未带」时保盘上，其余形态本方胜出），合并后再整文件原子回写
    ——并发的另一 run 刚落盘的判定与豁免键不再被本方旧快照覆盖丢失。
    ``deleted_fingerprints``：本方已删除的指纹（仲裁消费段）。按指纹合并
    只并键不删键，不显式剔除会让盘上另一进程写入的同指纹条目复活被删条目，
    人工仲裁决定随之失效。
    ``own_fingerprints``：本方本次真正动过的「己方指纹键」，传入后合并只取
    caller 台账里这些键，其余指纹一律不参与并集——run_audit 语义循环持开局
    快照反复回写（单轮最多 MAX_SEMANTIC_RUNS 个转写 run，可持续很久），循环
    期间他方仲裁消费可能已把快照里仍持有的 escalated 指纹从盘上台账删除；
    整快照并集会因盘上缺席（other is None）把它原样写回复活，只并己方键则
    无从复活。
    """
    with _findings_write_lock(project_root):
        merged = dict(_load_findings_ledger(project_root))
        for fp in tuple(deleted_fingerprints or ()):
            merged.pop(fp, None)
        if own_fingerprints is None:
            items = ledger.items()
        else:
            items = ((fp, ledger[fp]) for fp in own_fingerprints if fp in ledger)
        for fp, entry in items:
            other = merged.get(fp)
            if other is None:
                merged[fp] = entry
                continue
            entry_at = str(entry.get("updated_at", ""))
            other_at = str(other.get("updated_at", ""))
            if entry_at != other_at:
                if entry_at > other_at:
                    merged[fp] = entry
                continue
            # 同日平手：updated_at 由 _today() 生成、仅日期粒度，daemon 与
            # dashboard --serve 同日竞跑时本方可能仍持开局快照里的 suspected
            # 旧副本，而盘上另一 run 已为同指纹落盘裁决（updated_at 同为今天
            # 不分先后）——平手仅当「盘上已带裁决而本方未带」时保盘上（已
            # 裁决的 no-conflict 判定与豁免键不被旧快照覆盖丢失，code-review
            # e11faa0c441c）；其余形态（两侧都有/都无裁决）本方胜出——本方是
            # 本次 run 的最新视图，同一 run 此前落盘的中途副本也是更旧状态，
            # 终态不得被回退（否则 run 的末次保存恒输给自己轮内的中途落盘，
            # exempted_at/review_rounds/first_seen 等终态字段整体丢失）。
            if _has_verdicts(other) and not _has_verdicts(entry):
                continue
            merged[fp] = entry
        atomic_write_text(
            Path(project_root) / FINDINGS_RELPATH,
            json.dumps(merged, ensure_ascii=False, indent=2) + "\n",
        )


def _finding_fingerprint(finding: dict) -> str:
    """疑点指纹：sha256(kind + 两页 rel + 归一化规则行 + digits)。

    输入全部复用初筛的现成计算（_normalize_rule 与 _scan_semantic 同款 digits
    提取），不依赖 run 输出文本；两侧按 (page, 归一化规则行, digits) 排序后
    拼接，扫描顺序差异（甲乙互换）不产生新指纹。"""

    def _side(s: dict) -> tuple[str, str, str]:
        return (
            s["page"],
            _normalize_rule(s["rule"]),
            ",".join(re.findall(r"\d+(?:\.\d+)?", s["rule"])),
        )

    sa, sb = sorted((_side(finding["a"]), _side(finding["b"])))
    payload = "|".join((finding["kind"], *sa, *sb))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _page_hash(project_root: Path, rel: str) -> str:
    """页面现文 sha256（豁免键用全文哈希而非规则行指纹：同规则行在不同内容
    语境下判决会翻转，只有内容未变才豁免，内容一变即解冻重派）。"""
    return hashlib.sha256(
        _page_text_by_rel(project_root, rel).encode("utf-8")
    ).hexdigest()


def _new_finding_entry(finding: dict) -> dict:
    """新疑点入账（条目 schema 见设计：kind/pages/rules/page_hashes/verdicts/
    status/first_seen/updated_at；review_rounds 为升级轮次计数）。"""
    now = _today()
    return {
        "kind": finding["kind"],
        "pages": [finding["a"]["page"], finding["b"]["page"]],
        "rules": [finding["a"]["rule"], finding["b"]["rule"]],
        "page_hashes": {},
        "verdicts": [],
        "status": "suspected",
        "first_seen": now,
        "updated_at": now,
    }


def _record_verdict(
    entry: dict,
    verdict: str,
    commit: Optional[str] = None,
    page_hashes: Optional[dict] = None,
) -> None:
    """确定性判定入账：verdicts 追加判定/日期/提交，状态迁移，升级轮次清零。
    no-conflict 同时记录两页全文哈希（下次同指纹初筛的内容豁免键）。"""
    verdicts = entry.get("verdicts")
    if not isinstance(verdicts, list):
        # 台账条目人工编辑/旧版本可能缺 verdicts 键或类型损坏：就地补齐空
        # 列表走正常复核流程，不让单条损坏条目炸整轮 audit 车道。
        verdicts = []
        entry["verdicts"] = verdicts
    verdicts.append({"date": _today(), "verdict": verdict, "commit": commit})
    if page_hashes is not None:
        entry["page_hashes"] = page_hashes
    entry["status"] = "exempt" if verdict == "no-conflict" else "fixed"
    entry["review_rounds"] = 0
    entry["updated_at"] = _today()


# ── escalated 治理（add-knowledge-audit-escalation-consumption） ──────────


def _escalated_entries(ledger: dict) -> dict[str, dict]:
    """台账中 escalated 态条目（指纹 → 条目）；损坏条目跳过不炸车道。"""
    return {
        fp: e
        for fp, e in ledger.items()
        if isinstance(e, dict) and e.get("status") == "escalated"
    }


def _finding_age_days(first_seen, today=None) -> int:
    """自 first_seen 起算的龄期天数；日期串缺失/损坏按 0 计（不炸车道）。"""
    start_dt = parse_ts(str(first_seen or ""))
    end_dt = parse_ts(str(today or _today()))
    if start_dt is None or end_dt is None:
        return 0
    return max(0, (end_dt.date() - start_dt.date()).days)


def _escalated_summary(escalated: dict) -> Optional[dict]:
    """escalated 聚合汇总（1.2）：条数 + 最长龄期（自 first_seen 起算）。
    空台账返回 None，报告不出汇总节。"""
    if not escalated:
        return None
    today = _today()
    ages = [_finding_age_days(e.get("first_seen"), today) for e in escalated.values()]
    return {"count": len(ages), "max_age_days": max(ages) if ages else 0}


# 降频态拍出的行尾注记（evo-knowledge-audit-reminder-frequency-decay 1.4）：
# 提醒欠账仍在、节拍已放缓，缓解降频期间 todo 行龄期文案停留旧值的误导。
ESCALATED_DECAYED_NOTE = "（已降频为每周一拍、欠账仍在）"


def _escalated_todo_line(escalated: dict, decayed: bool = False) -> str:
    """todo.md 升级登记聚合行（1.3）：N 条待仲裁 + 最长龄期 + 仲裁清单路径
    （唯一人工入口）。空台账返回空串（upsert 按纯清理语义摘除残留行）。

    ``decayed=True`` 时行尾追加降频注记（evo-knowledge-audit-reminder-
    frequency-decay 1.4），其余文案逐字节不变（兼容既有全前缀 startswith
    断言）；仅 run_audit 收尾的节拍拍出路径传入，体检报告汇总
    （_escalated_summary）不经过本函数，不受节拍污染。"""
    if not escalated:
        return ""
    summary = _escalated_summary(escalated)
    line = (
        f"{TODO_ESCALATED_AGG_PREFIX}：{summary['count']} 条待人工仲裁"
        f"（最长龄期 {summary['max_age_days']} 天），请人工按指纹在 "
        f"{ARBITRATION_RELPATH} 登记仲裁决定（fingerprint/decision/decided_at/"
        f"note），框架检查点自动消费后恢复自动复核"
    )
    if decayed:
        line += ESCALATED_DECAYED_NOTE
    return line


def _state_date(state: dict, key: str) -> Optional[str]:
    """读状态文件中的 ``YYYY-MM-DD`` 日戳键；缺失/非字符串/空串按「无历史」
    返回 None（节拍判定按应拍处理，不静默抑制提醒）。"""
    val = state.get(key)
    return val if isinstance(val, str) and val else None


def _days_since(today: str, since: Optional[str]) -> Optional[int]:
    """``today - since`` 的天数（两串均 ``YYYY-MM-DD`` 或可解析时间戳）；
    since 缺席或任一日期串损坏返回 None（按无历史计，不猜天数）。"""
    if not since:
        return None
    end_dt = parse_ts(today)
    start_dt = parse_ts(since)
    if end_dt is None or start_dt is None:
        return None
    return max(0, (end_dt.date() - start_dt.date()).days)


def _escalated_prev_fingerprints(state: dict) -> Optional[list]:
    """读上次落库的 escalated 指纹集；缺失/类型损坏按无历史返回 None。
    条目内非字符串元素剔除（手编状态容错）。"""
    val = state.get(STATE_KEY_ESCALATED_FP_SET)
    if not isinstance(val, list):
        return None
    return [x for x in val if isinstance(x, str)]


def _escalated_set_shrank(escalated: dict, prev_fps: Optional[list]) -> bool:
    """当前 escalated 指纹集是否为上次落库集的**真子集**（集合减少）。
    上次集无历史（None）时 False；相等不算减少。"""
    if prev_fps is None:
        return False
    return set(escalated) < set(prev_fps)


def _escalated_reminder_due(
    escalated: dict,
    state: dict,
    today: str,
    stale_days: Optional[int] = None,
) -> tuple[bool, bool]:
    """escalated 聚合提醒节拍判定（evo-knowledge-audit-reminder-frequency-
    decay 1.1），返回 ``(本轮是否应拍, 本拍是否为降频态)``。纯函数：不读盘
    不写盘，供单测与 run_audit 收尾门控共用。

    口径（``stale_days`` 缺省时取 ``ConfigLoader.get_knowledge_lane_config``
    白名单解析的 ``knowledge.escalated_stale_days``（缺省 7），config 单源、
    本文件不设第二个 7 常量；run_audit 传入已解析的 ``cfg`` 值以与 disputed
    注记同口径）：

    1. 集合变化旁路：当前指纹集 ≠ ``last_escalated_fingerprint_set`` → 应拍
       （新增/减少疑点当日可见）；
    2. escalated 空集 → 应拍（走既有纯清理语义摘除残留行），降频态 False；
    3. 超龄判据：最长龄期（自 first_seen 起算，与 _escalated_summary/
       _disputed_targets 同口径）> stale_days（严格大于）；
    4. 降频态 = 超龄 且（无 ``last_escalated_consumed_date``，或今日距该日
       > stale_days）——即「持续零消费超阈值」；
    5. 应拍 = 非降频态（每日一拍）或 距 ``last_escalated_reminded_date``
       ≥ stale_days（降频后每 stale_days 天一拍）或 集合变化；否则跳过。
    6. 集合减少（当前集是上次集的真子集）视同消费活动：消费日按 today 计，
       降频态当日不成立（恢复每日节拍）——consume_arbitration 已记账时指纹
       集已同步更新（当前集==上次集），本判定只补人工删条目等未记账路径，
       不会双重记账。

    任一状态键缺失/类型损坏按「无历史」处理并走向本轮应拍，MUST NOT 静默
    抑制提醒。
    """
    if not isinstance(state, dict):
        state = {}
    if stale_days is None:
        stale_days = ConfigLoader.get_knowledge_lane_config({})[
            "escalated_stale_days"
        ]
    prev_fps = _escalated_prev_fingerprints(state)
    # 规则 6：集合减少按当日消费计（有效消费日）；否则取既有消费记账日。
    if _escalated_set_shrank(escalated, prev_fps):
        consumed_date: Optional[str] = today
    else:
        consumed_date = _state_date(state, STATE_KEY_ESCALATED_CONSUMED)
    if not escalated:
        return True, False
    set_changed = prev_fps is None or sorted(escalated) != sorted(prev_fps)
    overdue = any(
        _finding_age_days(e.get("first_seen"), today) > stale_days
        for e in escalated.values()
    )
    consumed_days = _days_since(today, consumed_date)
    decayed = overdue and (consumed_days is None or consumed_days > stale_days)
    reminded_days = _days_since(
        today, _state_date(state, STATE_KEY_ESCALATED_REMINDED)
    )
    due = (
        not decayed
        or set_changed
        or reminded_days is None
        or reminded_days >= stale_days
    )
    return due, decayed


def _pending_page_line_prefix(rel: str) -> str:
    """待人工发现逐页登记行的 upsert 前缀指纹（2.1）：固定段 + 页面 rel +
    「：」收尾。页 rel 互不为前缀（均以 ``.md`` 收尾的仓库相对路径），前缀
    收尾的「：」再加一层防错位；与 escalated 两前缀无前缀关系（常量定义处
    注释）。"""
    return f"{TODO_PENDING_PAGE_PREFIX}：{rel}："


def _pending_page_registrations(anchor_findings: list, overcap: list) -> dict:
    """本轮待人工发现按页聚合为 ``{rel: 登记行正文}``（evo-knowledge-audit-
    pending-consumption 2.1，design D2 逐页一行粒度）。

    两类发现归并到页：病灶⑥锚点发现（悬空/行号形态，取发现串页 rel 之后的
    发现正文逐条列明）与行数硬顶（``超 {LINE_CAP} 行硬顶（N 行）``）。登记
    正文以「；」连接逐发现段——页内单条发现与多条发现都是单行，上界为涉事
    页数（design D2：≤10 行量级，不随发现条数线性膨胀）。
    """
    reg: dict[str, list[str]] = {}
    for item in anchor_findings:
        # 发现串形态 ``"{rel_page}: {发现正文}"``（core.knowledge.
        # check_anchor_references 契约）；正文缺失（形态异常串）整串入行，
        # 不静默丢弃发现。
        text = str(item)
        rel, sep, body = text.partition(": ")
        if not sep or not rel:
            rel, body = text, "锚点发现（形态异常，原文如下）"
        reg.setdefault(rel, []).append(body)
    for item in overcap:
        rel = item["rel"] if isinstance(item, dict) else str(item)
        lines = item.get("lines", "?") if isinstance(item, dict) else "?"
        reg.setdefault(rel, []).append(f"超 {LINE_CAP} 行硬顶（{lines} 行）")
    return {rel: "；".join(bodies) for rel, bodies in reg.items()}


def _registered_pending_pages(project_root: Path) -> set:
    """todo.md 中本车道既有逐页登记行的页 rel 集合（摘行对账用，2.1）。

    只识别 ``- {TODO_PENDING_PAGE_PREFIX}：{rel}：`` 形态行；todo.md 缺席或
    读取失败返回空集（fail-open：缺席页清理交下轮对账重试，不掀翻体检收尾）。
    """
    todo_path = Path(project_root) / ".fenix" / "todo.md"
    try:
        text = todo_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        # UnicodeDecodeError 同族防线（code-review item ff87e91b6a10）：手编
        # 混入非 UTF-8 字节抛 ValueError 系异常、非 OSError 子类，漏捕沿
        # _sync_pending_page_todo_lines → run_audit 穿出令当日体检不落盘、
        # 此后每个检查点恒失败刷屏；与 _read_state/_load_findings_ledger
        # 及 core.knowledge._stale_distill_retry_lines 的双捕口径对齐，
        # 维持空集 fail-open 语义（缺席页清理交下轮对账重试）。
        return set()
    head = f"- {TODO_PENDING_PAGE_PREFIX}："
    pages: set = set()
    for ln in text.splitlines():
        if not ln.startswith(head):
            continue
        rel = ln[len(head):].split("：", 1)[0].strip()
        if rel:
            pages.add(rel)
    return pages


def _sync_pending_page_todo_lines(project_root: Path, registrations: dict, log) -> None:
    """待人工发现逐页登记同步（2.1）：发现集变化整行替换、页内发现清零整行
    摘除，不留陈旧欠账行（design D2 upsert 替换语义）。

    逐页调 ``upsert_todo_line``：在册页以本轮发现整行替换（内容未变时 upsert
    幂等短路零写盘零提交）；上一轮在册而本轮零发现的页以空行纯清理摘除。
    OSError 逐页降级 WARNING（fail-open 对齐 escalated 聚合行口径），不掀翻
    收尾——报告/日戳/last_scale 照常落盘。
    """
    stale = _registered_pending_pages(project_root) - set(registrations)
    for rel in sorted(stale):
        try:
            upsert_todo_line(project_root, _pending_page_line_prefix(rel), "", log=log)
        except OSError as e:
            log.warning("knowledge", f"待人工发现 todo 摘行失败（fail-open）：{e}")
    for rel in sorted(registrations):
        line = f"{_pending_page_line_prefix(rel)}{registrations[rel]}"
        try:
            upsert_todo_line(project_root, _pending_page_line_prefix(rel), line, log=log)
        except OSError as e:
            log.warning("knowledge", f"待人工发现 todo 登记失败（fail-open）：{e}")


def _disputed_line(since: str, fps: list[str]) -> str:
    """页顶 disputed 注记行（design D3 格式）。不含 knowledge: 前缀、不引用
    archive 路径（marker 三红线），fps 为指纹前缀 8 位列表（逗号连接无空格，
    排序保形——同页同条目集多次生成注记逐字节稳定）。"""
    return f"<!-- disputed: since={since} fps={','.join(sorted(fps))} -->"


def _disputed_targets(escalated: dict, stale_days: int, logger=None) -> dict[str, str]:
    """超龄 escalated 条目 → 涉事页期望注记行（2.1）。

    龄期（自 first_seen 起算）严格大于 stale_days 才注记；同页多条超龄条目
    收敛为一条注记（since 取最早 first_seen，fps 并集）。``logger`` 为可选
    日志器（缺省 null_logger），pages 损坏条目的就地归一 WARNING 经其留痕
    （code-review cb087d100832：此前函数内引用未定义的 ``log`` 名，台账
    pages 写坏即抛 NameError 中断体检车道，恰炸在本注释声称的防御点上）。"""
    log = logger or null_logger()
    by_page: dict[str, list[tuple[str, str]]] = {}
    today = _today()
    for fp, entry in escalated.items():
        if _finding_age_days(entry.get("first_seen"), today) <= stale_days:
            continue
        # pages 人工编辑/旧版本可能写坏为非 list 值（如字符串）：直接迭代会
        # 逐字符产出单字符「页路径」，_sync_disputed_annotations 对每个字符各
        # 走一次越界复核并 WARNING 刷屏、注记同步失效。就地归一为空列表并
        # WARNING 留痕（与 _record_verdict 对 verdicts 的就地补齐、
        # page_hashes/review_rounds 的就地归一口径一致），不让单条损坏条目
        # 制造注记噪音（code-review 7e6cacb85283）。
        pages = entry.get("pages")
        if not isinstance(pages, list):
            log.warning(
                "knowledge",
                f"audit 台账条目 pages 类型损坏（{type(pages).__name__}），"
                f"就地归一为空列表，本轮不出 disputed 注记：fp={str(fp)[:8]}",
            )
            pages = []
            entry["pages"] = pages
        for rel in pages:
            if isinstance(rel, str) and rel:
                by_page.setdefault(rel, []).append(
                    (str(entry.get("first_seen") or ""), str(fp)[:8])
                )
    return {
        rel: _disputed_line(
            min((seen for seen, _ in items if seen), default="") or today,
            [fp for _, fp in items],
        )
        for rel, items in by_page.items()
    }


def _annotation_insert_index(lines: list[str]) -> int:
    """注记插入位（design D3）：H1 与既有 knowledge marker 之后、独立成行。
    H1 取其行的下一行；marker 取注释块结束行（``-->`` 所在行）的下一行——
    marker 契约允许跨行（spec/knowledge/README.md 展示的多行形态，_MARKER_RE
    亦 DOTALL 容跨行），按「起始行 i+1」会把注记插进注释块内部、被
    _parse_marker 当作 marker 字段文本解析出垃圾字段。二者取较大者；都不在
    场（导航页等）插页首。"""
    pos = 0
    for i, ln in enumerate(lines[:10]):
        if ln.startswith("# "):
            pos = i + 1
    text = "\n".join(lines)
    m = _MARKER_RE.search(text)
    if m:
        start_line = text.count("\n", 0, m.start())
        if start_line < 10:  # 既有口径：只认页首 10 行内的 marker
            pos = max(pos, text.count("\n", 0, m.end()) + 1)
    return pos


def _read_text_for_rewrite(path: Path) -> Optional[str]:
    """「读入后整页回写」路径的读入辅助（code-review cbd86b36d5c1）。

    此前各回写路径以 ``errors="replace"`` 读入：页面含非 UTF-8 字节时读取
    阶段即被整体替换成 U+FFFD，任何一次单行机械修复都会把同页无关内容以
    损坏形态落盘并随 audit fix 自动提交——为修一行悬空引用损坏整页。改用
    strict 解码（缺省 errors 口径）：不可解码页返回 None，调用方按既有
    「盘面已变转待人工」口径跳过回写，不为修一行损坏整页；OSError 同样
    折算 None，「防盘面并发变化中断整轮体检」的原意保持不变。
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _merge_annotation_span(
    text: str, dm: "re.Match", replacement: Optional[str] = None
) -> str:
    """跨行 disputed 注记 span 的摘除/替换合并（code-review 1a7a401d44d6）：
    保留首行注记前缀与末行注记后缀，中间注记本体以 ``replacement`` 替换
    （缺省即摘除）后拼回一行并剥行尾空白。返回空串表示 span 整块可删行
    （注记独立成行的框架写入形态）。摘除跨行注记且首行前缀与末行后缀均
    紧贴注记定界符（无空白缓冲）时补一个空格分隔，防两段正文粘连成错词
    （code-review 164273216944）。"""
    head = text[text.rfind("\n", 0, dm.start()) + 1 : dm.start()]
    nl_after = text.find("\n", dm.end())
    tail = text[dm.end() : len(text) if nl_after == -1 else nl_after]
    # head 与 tail 原属不同行，span 吞并了换行且摘除（无 replacement）时两侧
    # 紧贴正文直接拼接会无分隔粘连；两侧均为非空正文时补一个空格保持可读。
    # replacement 在场（更新路径）时注记定界符自带头尾缓冲，不做处理。
    if not replacement and head and tail and "\n" in text[dm.start() : dm.end()]:
        tail = " " + tail
    return (head + (replacement or "") + tail).rstrip()


def _sync_disputed_annotations(
    project_root: Path,
    desired: dict[str, str],
    restrict_pages=None,
    logger=None,
) -> tuple[list[str], list[str]]:
    """把涉事页顶 disputed 注记对齐到期望态（写入/更新/摘除）。

    ``desired`` 为页 rel → 期望注记行；不在期望态的受限页摘除既有注记（消费
    摘除 / 台账清零自愈共用）。``restrict_pages`` 限定可触碰页（消费段传涉事
    页保持轻量；缺省不限）。``logger`` 为可选日志器（缺省 null_logger），
    越界页 WARNING 经其留痕。写前查 150 行硬顶（超限跳过留痕不写，返回值第二
    元）；既有注记为原位替换（行数不变，无硬顶问题）。返回 ``(改写页, 跳过页)``。
    """
    log = logger or null_logger()
    pages = set(desired)
    if restrict_pages is not None:
        # 并集而非交集：受限页是「允许触碰」上限，desired 为空（消费摘除 /
        # 台账清零自愈）时受限页上的既有注记仍须被摘除——交集会让摘除场景
        # 空转（desired 空集 × restrict = 空集，注记永久残留）。
        pages |= set(restrict_pages)
    changed: list[str] = []
    skipped: list[str] = []
    kroot = (Path(project_root) / KNOWLEDGE_DIR).resolve()
    for rel in sorted(pages):
        path = Path(project_root) / rel
        # 越界复核（对齐 core.knowledge 同族写面 resolve().relative_to()
        # 收口）：desired 键与 restrict_pages 均源自疑点台账条目的 pages
        # 字段，台账是人工可编辑文件，其余字段处处按「人工编辑/旧版本写坏」
        # 防御性归一，pages 拼路径前同样收口——rel 含 ``../`` 相对段或绝对
        # 形态时注记的插入/摘除会落到真相源目录之外的任意文件。越界页按损坏
        # 台账同款口径 WARNING 留痕并跳过该页（不写不摘，不计入 skipped——
        # 该返回值消费侧按 150 行硬顶文案上报），不让单条损坏条目炸注记同步。
        try:
            path.resolve().relative_to(kroot)
        except (ValueError, OSError):
            log.warning(
                "knowledge",
                f"audit 台账条目 pages 越出真相源目录（损坏或被篡改），"
                f"跳过该页 disputed 注记同步：{rel!r}",
            )
            continue
        if not path.is_file():
            continue
        # 读入走 strict 辅助（code-review cbd86b36d5c1）：非 UTF-8 页跳过注记
        # 同步，不把 replace 出的 U+FFFD 损坏面随回写落盘；OSError 口径不变
        # （静默跳过，本函数无 manual 登记通道）。
        text = _read_text_for_rewrite(path)
        if text is None:
            continue
        lines = text.splitlines()
        # 定位走全文级口径（code-review 1a7a401d44d6，同 _annotation_insert_index
        # 的 text 级搜索）：disputed 注记契约允许跨行书写（_DISPUTED_RE 已
        # DOTALL 容跨行），逐行 search 永远漏配多行形态——idx 恒 None 走插入
        # 分支，页顶叠加新注记而旧注记永不摘除。DOTALL 全文搜索后换算起始
        # 行号，摘除/更新按匹配 span 首尾偏移回写。
        dm = _DISPUTED_RE.search(text)
        idx = matched = None
        if dm:
            idx = text.count("\n", 0, dm.start())
            matched = dm.group(0)
        new_line = desired.get(rel)
        # 摘除/更新按注记子串操作而非盲删/整行覆盖：注记与正文同行（人工编辑/
        # 外部工具写入）时整行删除会连带丢正文、整行覆盖会把正文抹成纯注记
        # 行。仅当注记独占整行（strip 后与匹配全等，框架写入侧形态）才整行
        # 删/换；跨行注记走 _merge_annotation_span 保留首行前缀与末行后缀。
        if new_line is None:
            if idx is None:
                continue
            if "\n" in matched:
                merged = _merge_annotation_span(text, dm)
                lines[idx : idx + matched.count("\n") + 1] = [merged] if merged else []
            else:
                old = lines[idx]
                if old.strip() == matched:
                    del lines[idx]
                else:
                    # 只剔除行内注记子串，不连带丢同行正文；顺带剥掉注记摘除后
                    # 露出的行尾空白（免得给下轮 format 扫描留脏行）。
                    lines[idx] = old.replace(matched, "").rstrip()
        elif idx is not None:
            if "\n" in matched:
                # 跨行注记已是期望态（空白归一后全等）则免写，不产生空转改写
                if " ".join(matched.split()) == new_line:
                    continue
                merged = _merge_annotation_span(text, dm, new_line)
                lines[idx : idx + matched.count("\n") + 1] = [merged] if merged else []
            else:
                old = lines[idx]
                if old.strip() == new_line:
                    continue
                if old.strip() == matched:
                    lines[idx] = new_line
                else:
                    # 只替换行内注记子串，保留同行正文
                    lines[idx] = old.replace(matched, new_line)
        else:
            # 150 行硬顶（红线三）：写入前查行数，新增一行不得越顶
            if len(lines) + 1 > LINE_CAP:
                skipped.append(rel)
                continue
            lines.insert(_annotation_insert_index(lines), new_line)
        new_text = "\n".join(lines)
        if text.endswith("\n"):
            new_text += "\n"
        atomic_write_text(path, new_text)
        changed.append(rel)
    return changed, skipped


def _load_arbitration_list(project_root: Path) -> list[dict]:
    """读人工仲裁清单（fail-open：缺失/损坏/形态不符 → 空清单）。裸数组或
    ``{"decisions": [...]}`` 两种形态均可（人工手写容错）。"""
    path = Path(project_root) / ARBITRATION_RELPATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # 同 _read_state 口径：手编清单深嵌套 json 解析递归爆栈按空清单
        # fail-open，不令仲裁消费段每 300s 检查点重复失败。
        return []
    if isinstance(data, dict):
        data = data.get("decisions")
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict)]


@contextmanager
def _arbitration_write_lock(project_root: Path):
    """仲裁清单读改写窗口的进程间互斥（flock，``.fenix/knowledge_audit_arbitration.lock``）。

    同 _findings_write_lock 口径：daemon 与 dashboard --serve 两进程并发消费
    不同条目时各持开局快照，后写者的 kept 整体覆盖先写者刚落盘的剔除结果，
    已消费条目被写回清单且此后每轮 300s 检查点因台账条目已删恒走「指纹未知」
    warning 分支、consumed 为空不回写，残留条目无法被框架自动摘除
    （code-review f619e62ef214，对齐 _findings_write_lock 的处置）。锁实现走
    _file_write_lock 单点口径。
    """
    with _file_write_lock(project_root, "knowledge_audit_arbitration.lock"):
        yield


def _arbitration_entry_key(entry: dict) -> str:
    """仲裁条目同一性键（规范化 JSON）：消费剔除按完整条目对账而非仅指纹——
    同指纹可并存多条（合法 decision 已消费、非法 decision 跳过留痕），按指纹
    剔除会误吞跳过留痕条目。"""
    return json.dumps(entry, ensure_ascii=False, sort_keys=True)


def _arbitration_warned_keys(project_root: Path) -> set[str]:
    """读状态文件里已告警过的仲裁跳过条目键（fail-open 空集；读侧不加锁，
    回写侧持 _state_write_lock 重读盘上状态合并）。"""
    raw = _read_state(project_root).get("arbitration_warned")
    return {k for k in raw if isinstance(k, str)} if isinstance(raw, list) else set()


def _save_arbitration_list(project_root: Path, consumed: list[dict]) -> None:
    """仲裁清单回写（持进程间文件锁 + 按条目合并，对齐 _save_findings_ledger）。

    持锁重读盘上最新清单、只剔除本方已消费条目（按 _arbitration_entry_key 对
    账）后整文件原子回写：另一进程并发消费刚剔除的条目不复活（盘上已缺席），
    另一进程保留/人工新写入的条目不丢失——消除两进程并发消费时后写者 kept
    整体覆盖先写者的 last-writer-wins。本方跳过留痕条目不在此回添：kept ⊆
    开局快照，盘上仍在场的已随盘上清单保留，盘上已缺席的（他方已消费或人工
    已移除）回添即复活已消费条目。
    """
    with _arbitration_write_lock(project_root):
        consumed_keys = {_arbitration_entry_key(e) for e in consumed}
        merged = [
            e
            for e in _load_arbitration_list(project_root)
            if _arbitration_entry_key(e) not in consumed_keys
        ]
        atomic_write_text(
            Path(project_root) / ARBITRATION_RELPATH,
            json.dumps(merged, ensure_ascii=False, indent=2) + "\n",
        )


def consume_arbitration(
    project_root,
    logger=None,
    config: Optional[dict] = None,
) -> dict:
    """人工仲裁清单独立消费段（2.2）。

    由 knowledge_daily_check 在 audit_enabled 门控后、自然日防重短路前调用：
    不依赖当日体检是否已跑，每次 300s 检查点都执行，人工写入当日生效。命中
    台账 escalated 指纹且 decision 合法 → 判定与人工 note 落状态文件历史留痕
    （arbitration_history，条目随即删除、_record_verdict 的就地变更不落持久层，
    故不调用）→ 删台账条目（条目缺席即恢复该页对自动复核，既有
    _new_finding_entry 重建语义，零新机制）→ 摘涉事页 disputed 注记并走既有
    ``[fenix] knowledge`` 提交路径自提交（摘除残留不成为下一轮 carryover
    告警源）。非法 decision / 未知指纹 / 非 escalated 状态：跳过留痕，不抛错
    不阻断审计（同条目仅首次 WARNING，重复检查点降级 debug——已告警条目键
    持久化到状态文件，code-review 13f2e2de4c39）。既无消费也无新告警时零写
    零提交（保持周期执行的轻量）。

    挂载现状：本段当前仅由 daemon 300s 检查点单进程串行调用（fenixd.py
    knowledge 检查点，dashboard 未挂载本车道）；本文件的进程间锁与按指纹
    合并回写按「将来可能挂载 dashboard --serve 第二写入方」防御性设计，
    非现存并发事实。
    """
    project_root = Path(project_root)
    log = logger or null_logger()
    decisions = _load_arbitration_list(project_root)
    if not decisions:
        return {"triggered": False, "consumed": 0}
    ledger = _load_findings_ledger(project_root)
    consumed: list[dict] = []
    kept: list[dict] = []
    pages_touched: set[str] = set()
    # 跳过条目按条目键降噪：跳过条目留在盘上清单不消费、本段又挂在自然日防重
    # 短路之前每 300s 检查点都执行——人工留置的陈旧/笔误条目（对已被消费删除
    # 的指纹登记裁决、decision 拼写错误）会每 300s 重复一条 WARNING 刷屏且无
    # 自愈出口。已告警键持久化到状态文件（封顶 ARBITRATION_WARNED_CAP），同
    # 条目仅首次 WARNING、后续降级 debug；人工修正条目后条目键随之变化自然
    # 重新告警。
    warned = _arbitration_warned_keys(project_root)
    new_warned: list[str] = []

    def _warn_skip(key: str, message: str) -> None:
        if key in warned or key in new_warned:
            log.debug("knowledge", f"{message}（同条目已告警，降噪为 debug）")
        else:
            log.warning("knowledge", message)
            new_warned.append(key)

    for item in decisions:
        fp = str(item.get("fingerprint") or "")
        decision = str(item.get("decision") or "")
        if decision not in ARBITRATION_DECISIONS:
            _warn_skip(
                _arbitration_entry_key(item),
                f"仲裁清单条目 decision 非法（{decision!r}），跳过留痕："
                f"fp={fp[:8]} note={item.get('note')!r}",
            )
            kept.append(item)
            continue
        entry = ledger.get(fp)
        if not isinstance(entry, dict) or entry.get("status") != "escalated":
            _warn_skip(
                _arbitration_entry_key(item),
                f"仲裁清单条目指纹未知或非 escalated 状态，跳过留痕：fp={fp[:8]}",
            )
            kept.append(item)
            continue
        # 删条目前不留状态迁移：条目随即删除且 _save_findings_ledger 按
        # deleted_fingerprints 显式剔除同指纹，_record_verdict 的就地变更不落
        # 任何持久层（死调用）；判定与人工 note 改落状态文件历史留痕（见下）。
        # 消费 = 台账条目删除，缺席即恢复自动复核（页对矛盾仍在时下一轮 audit
        # 以新 suspected 条目重开）
        # pages 类型损坏（非 list，如字符串）按字符迭代会产出单字符「页路径」
        # 逐字符做注记摘除越界复核并 WARNING 刷屏。就地归一为空列表（与
        # _disputed_targets 的归一口径一致）跳过本条涉事页注记摘除；条目随即
        # 删除，写回台账无意义（code-review 7e6cacb85283）。
        arb_pages = entry.get("pages")
        if not isinstance(arb_pages, list):
            log.warning(
                "knowledge",
                f"audit 台账条目 pages 类型损坏（{type(arb_pages).__name__}），"
                f"就地归一为空列表，本条涉事页注记摘除跳过：fp={fp[:8]}",
            )
            arb_pages = []
        pages_touched |= {p for p in arb_pages if isinstance(p, str)}
        del ledger[fp]
        consumed.append(item)
        log.info(
            "knowledge",
            f"仲裁清单消费：fp={fp[:8]} decision={decision} "
            f"note={item.get('note')!r}，台账条目已删除，恢复自动复核",
        )
    if new_warned:
        # 已告警键集合回写：持 _state_write_lock 重读盘上状态，以刚读到的盘上
        # 键集合为基底并上本方新增键（对齐下方 arbitration_history 段口径）
        # ——锁外快照 warned 仅作本段告警降噪判重，不参与回写基底，另一进程
        # 并发落盘的告警键/历史/日戳不被本方快照覆盖；无新告警时零写，保持
        # 检查点未命中路径的轻量。
        with _state_write_lock(project_root):
            state = _read_state(project_root)
            fresh = state.get("arbitration_warned")
            fresh_keys = (
                {k for k in fresh if isinstance(k, str)}
                if isinstance(fresh, list)
                else set()
            )
            state["arbitration_warned"] = sorted(
                fresh_keys | set(new_warned)
            )[-ARBITRATION_WARNED_CAP:]
            _write_state(project_root, state)
    if not consumed:
        return {"triggered": False, "consumed": 0, "skipped": len(kept)}
    # 仲裁判定留痕：台账条目与清单条目均已删除，_record_verdict 的判定不落盘
    # ——判定/人工 note/指纹落状态文件历史（封顶 50 条最旧先出），裁决依据
    # 事后可审计追溯。持 _state_write_lock 重读盘上状态再合并回写（对齐
    # _save_findings_ledger 口径）：daemon 与 dashboard --serve 两进程并发
    # 消费/收尾时，后写者的开局快照不覆盖先写者刚落盘的历史与其他键。
    with _state_write_lock(project_root):
        state = _read_state(project_root)
        hist = state.get("arbitration_history")
        hist = (
            [e for e in hist if isinstance(e, dict)]
            if isinstance(hist, list)
            else []
        )
        hist.extend(
            {
                "fingerprint": str(item.get("fingerprint") or ""),
                "decision": str(item.get("decision") or ""),
                "note": item.get("note"),
                "decided_at": item.get("decided_at"),
                "consumed_at": _today(),
            }
            for item in consumed
        )
        state["arbitration_history"] = hist[-50:]
        # 节拍记账（evo-knowledge-audit-reminder-frequency-decay 1.3）：consumed
        # 非空才进本段（上方 if not consumed 已提前返回），消费日重置零消费
        # 计时、清除上次提醒日（下一轮体检按无历史应拍，恢复每日节拍）、指纹
        # 集同步为消费后的 escalated 余集（人工删条目外的消费路径不再被
        # run_audit 侧「集合减少」判定重复记账）。消费判定、台账删除、disputed
        # 注记摘除与自提交行为不变，仅追加状态键记账。consumed 为空时零写
        # （上方提前返回），保持检查点未命中路径的轻量。
        state[STATE_KEY_ESCALATED_CONSUMED] = _today()
        state.pop(STATE_KEY_ESCALATED_REMINDED, None)
        state[STATE_KEY_ESCALATED_FP_SET] = sorted(_escalated_entries(ledger))
        _write_state(project_root, state)
    # 只删条目不改他键：own_fingerprints 传空集，开局快照（上方 _load 得到的
    # ledger）不参与并集、仅 deleted_fingerprints 生效——快照里他方已消费/
    # 删除的 escalated 指纹不因盘上缺席被本方原样写回复活、人工仲裁决定不被
    # 静默作废（同 run_audit 语义循环的己方指纹键合并纪律）。
    _save_findings_ledger(
        project_root,
        ledger,
        deleted_fingerprints={
            str(item.get("fingerprint") or "") for item in consumed
        },
        own_fingerprints=set(),
    )
    _save_arbitration_list(project_root, consumed)
    # 摘注记按消费后台账现状重算期望态、只限涉事页：同页其余 escalated 条目
    # 仍超龄在册时注记改写（fps 收敛）而非误摘。期望态从盘上台账重读（对齐
    # run_audit 收尾重读口径）：本地 ledger 是本段开局快照，将来挂载
    # dashboard --serve 第二写入方时，同页他方在册而快照缺失的 escalated 条目
    # 若按快照重算会被当「该页无超龄条目」整条误摘。
    changed: list[str] = []
    removed = 0
    core = load_knowledge_core()
    if core is None:
        log.warning(
            "knowledge",
            "仲裁消费后注记摘除跳过：core.knowledge 不可用（下一轮 audit 补同步）",
        )
    else:
        cfg = ConfigLoader.get_knowledge_lane_config(config or {})
        desired = _disputed_targets(
            _escalated_entries(_load_findings_ledger(project_root)),
            cfg["escalated_stale_days"],
            logger=log,
        )
        # 写段取蒸馏锁（同 run_audit 注记同步段口径）：_sync_disputed_annotations
        # 是对知识页的读盘-改行-整页原子回写，仲裁消费挂在 300s 检查点上、与
        # 归档事件触发的蒸馏 run 并发时，消费段基于读时快照的回写会覆盖蒸馏
        # run 刚写入的页面内容（丢失蒸馏产出），反之消费段的注记变更也会被蒸
        # 馏 run 随后回写丢弃（code-review b018e793634e）。本调用链
        # （knowledge_daily_check → 本段）不持蒸馏锁，无自阻塞。
        with knowledge_distill_lock(project_root):
            changed, _skipped = _sync_disputed_annotations(
                project_root, desired, restrict_pages=pages_touched, logger=log
            )
            # changed 含写入、更新（desired 命中、同页其余超龄条目存活时的收敛
            # 改写）与摘除（desired 缺席）三类盘面变更，按 desired 命中与否区分
            # 计数；提交摘要统一「注记同步」对齐 run_audit 口径，摘除页数另计。
            removed = sum(1 for rel in changed if rel not in desired)
            if changed:
                try:
                    # pathspec 收窄为本轮实际改写页列表（对齐 run_audit 注记同步
                    # 段 5e5e4ea03d8c 纪律）：整目录 pathspec 会把进锁前已在场的
                    # carryover（人工编辑、前序 fail-open 留盘产出）一并卷进本笔
                    # 提交，污染提交归属；carryover 留工作区由收尾 leftover 曝光。
                    resolve_commit(core)(
                        project_root,
                        sorted(changed),
                        f"[fenix] knowledge: audit disputed 注记同步（{len(changed)} 页）",
                    )
                except Exception as e:  # noqa: BLE001 - 提交失败 fail-open（内容已在盘上）
                    log.warning("knowledge", f"仲裁摘注记提交失败（fail-open）：{e}")
    return {
        "triggered": True,
        "consumed": len(consumed),
        "skipped": len(kept),
        "annotations_removed": removed,
    }


# ── 每日检查点（Fenix Harness 主循环挂载入口） ──────────────────────────────────


def knowledge_daily_check(
    project_root,
    config: Optional[dict] = None,
    logger=None,
    audit_lane: Optional[Callable] = None,
) -> dict:
    """daemon 主循环 300s 周期调用的每日检查点（audit 车道）。

    门控与防重语义：
    - ``knowledge.audit_enabled`` 门控；
    - 车道按状态文件的自然日戳同自然日防重（只跑一次）。该防重仅在单写入方
      （daemon 300s 检查点）前提下成立：读日戳与执行体检之间无跨进程互斥，
      跨进程并发不在覆盖范围（见 consume_arbitration docstring 末尾
      「挂载现状」段，code-review cab1fb7126c4）；
    - 触发时点门（add-knowledge-audit-run-at）：自然日防重之外，体检段还须
      本地时刻 ≥ 生效时点（``knowledge.audit_run_at``，缺省 04:00）才执行；
      未到点静默跳过且不落日戳，到点后的第一个检查点执行。仲裁清单消费段
      不受该门影响，每检查点独立执行；
    - 禁用或当日已跑 → 静默返回，零日志噪音（禁用跳过场景）；
    - 车道抛异常记日志不更新日戳（下一周期重试），不中断主循环（挂载侧同款
      try/except）。
    """
    project_root = Path(project_root)
    log = logger or null_logger()
    cfg = ConfigLoader.get_knowledge_lane_config(config or {})
    audit_enabled = cfg["audit_enabled"]
    if not audit_enabled:
        return {"triggered": False, "reason": "disabled"}
    state = _read_state(project_root)
    today = _today()
    results: dict[str, dict] = {}

    # 仲裁清单独立消费段（2.2）挂防重短路之前：若挂 escalated-skip 分支（audit
    # 车道内），当日体检已跑后防重会整段短路车道，人工写入要等次日体检才被
    # 消费，「当日生效」不成立；独立消费段不依赖当日体检是否已跑，每次 300s
    # 检查点都执行。异常记日志不阻断审计主车道。
    try:
        arb = consume_arbitration(project_root, logger=log, config=config)
    except Exception as e:  # noqa: BLE001 - 消费段异常不中断主循环
        log.error("knowledge", f"仲裁清单消费段执行失败（不阻断审计）：{e}")
        arb = {"triggered": False, "error": str(e)}
    if arb.get("triggered"):
        results["arbitration"] = arb

    # 自然日防重仅在单写入方（daemon 300s 检查点）前提下成立：上方 _read_state
    # 读日戳与本处执行体检之间无跨进程互斥、也无当日预占位写，第二写入方同日
    # 并发会各自读到旧日戳竞跑整轮体检（跨进程并发不在覆盖范围，见
    # consume_arbitration 尾注「挂载现状」段，code-review cab1fb7126c4）。
    if state.get("last_audit_date") != today:
        # 触发时点门（add-knowledge-audit-run-at）：自然日防重之外还须本地
        # 时刻 ≥ 生效时点（knowledge.audit_run_at，缺省 04:00）才执行体检段。
        # HH:MM 定长零填充格式下字符串字典序即时间序，直接比较。未到点静默
        # 跳过且不落日戳（落了日戳会把当日体检挡死在防重上，到点后的第一个
        # 检查点自然执行，与既有「前置未就绪不落日戳」口径一致）；仲裁清单
        # 消费段在上方已独立执行，不受本门影响。audit_enabled=false 时整段
        # 在上方短路，本门不参与判定。
        run_at = cfg["audit_run_at"]
        if time.strftime("%H:%M") < run_at:
            log.info(
                "knowledge",
                f"未到审计时点（生效 {run_at}），体检段跳过（不落日戳）",
            )
        else:
            try:
                lane = audit_lane or run_audit
                res = lane(project_root, logger=log, config=config) or {}
            except Exception as e:  # noqa: BLE001 - 周期车道异常不中断主循环
                log.error("knowledge", f"audit 车道执行失败（下周期重试）：{e}")
                res = {"ok": False, "error": str(e)}
            results["audit"] = res
            # 前置未就绪的跳过不落日戳（core 缺失 / 知识目录尚未建好，前置就绪
            # 后当日即可补跑）；正常体检（含零病灶/机械修复）落日戳，同自然日只跑
            # 一次。
            if res.get("ok", False) and res.get("reason") not in (
                "knowledge-core-unavailable",
                "no-knowledge-dir",
            ):
                # 回写前持 _state_write_lock 重读盘上状态合并（本 SPEC 3.2）：车道
                # 内部（run_audit）可能已写 last_scale 等键，本地 state 是检查点
                # 开头的陈旧副本，直接回写会把它覆盖丢失（规模趋势「上次 X 行」
                # 基线随之失效）；持锁重读再改写，另一进程并发落盘的键同样不丢。
                with _state_write_lock(project_root):
                    state = _read_state(project_root)
                    state["last_audit_date"] = today
                    _write_state(project_root, state)

    return {"triggered": bool(results), "today": today, "results": results}


# ── 页面收集与病灶扫描 ───────────────────────────────────────────────────


def _collect_pages(
    project_root: Path, unreadable: Optional[list[str]] = None
) -> list[dict]:
    """收集能力页与导航页（relpath + 文本）。graph/ 产物非真相源本体，跳过。

    unreadable 为可选出参：单页读取失败（扫描后盘面已变抛 OSError）时登记
    「盘面已变转待人工」明细并跳过该页，不让单文件故障穿出 run_audit 令
    整轮体检反复失败（对齐 _apply_mechanical 的防护口径）；domains 目录
    列举失败同样登记明细，按仅剩导航页候选降级（code-review 0b0c225e965a）。
    """
    kdir = Path(project_root) / KNOWLEDGE_DIR
    pages: list[dict] = []
    if not kdir.is_dir():
        return pages
    candidates = [kdir / "index.md"]
    dom = kdir / "domains"
    if dom.is_dir():
        try:
            candidates.extend(sorted(dom.rglob("*.md")))
        except OSError:
            # domains 目录在盘但不可读（权限/EIO）：fail-open 跳过域能力页收集
            # 并登记 unreadable 转待人工，不让 OSError 穿出 _scan_pages 令整轮
            # 体检反复失败（code-review 0b0c225e965a，口径对齐
            # knowledge_backfill.build_chain_index 的目录列举失败防护）。
            if unreadable is not None:
                unreadable.append(
                    f"{dom}：目录列举失败（目录在盘但不可读），"
                    "域能力页本轮体检跳过转待人工"
                )
    for path in candidates:
        if not path.is_file():
            continue
        # 候选区显式豁免（add-knowledge-inbox-pipeline 1.2）：_inbox 为自由
        # 格式区不守能力页契约，收集范围未来变更时本守卫钉死豁免不误伤
        # （现状候选集只有 index.md 与 domains/ rglob，天然不含，防的是误伤）
        if INBOX_DIRNAME in path.relative_to(kdir).parts:
            continue
        rel = path.relative_to(project_root).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            if unreadable is not None:
                unreadable.append(
                    f"{rel}：盘面已变（文件不可读或已删除），本页本轮体检转待人工"
                )
            continue
        pages.append(
            {
                "rel": rel,
                "path": path,
                "text": text,
            }
        )
    return pages


def _parse_marker(text: str) -> Optional[dict]:
    m = _MARKER_RE.search(text)
    if not m:
        return None
    fields: dict[str, str] = {}
    for token in m.group(1).split():
        if "=" not in token:
            # 截断防御（code-review a03d19002947，对齐 core.knowledge
            # .parse_marker 的宁报不漏防线）：按空白切 token 的宽松解析遇到裸
            # token——典型为 ``sources=a, b`` 逗号后带空格时被空白截断的后半
            # 段——此前被静默丢弃，被丢弃的溯源项既不进悬空判定
            # （missing_sources）也不被 _clean_sources 处置，b 指向已消失归档
            # 时 audit 车道恒不报告也不修复。整 marker 判 None 使该页计入
            # no_marker 报告项进待人工视野。
            return None
        k, _, v = token.partition("=")
        fields[k] = v
    if (fields.get("sources") or "").endswith(","):
        # 防线一（对齐 core.knowledge.parse_marker）：sources 项以逗号收尾 =
        # 该项后被空白截断（或空尾项），同判 None 进待人工视野。
        return None
    return fields if fields else None


def _existing_archives(project_root: Path) -> Optional[set[str]]:
    """spec/archive 在盘归档的基名集合；目录在盘但不可读（权限/EIO）时返回
    None（code-review 0b0c225e965a）：fail-open 不让 OSError 穿出 _scan_pages /
    _apply_mechanical 令整轮体检反复失败，同时不可按空集降级——空集会把存量
    合法归档引用全部误判悬空，触发 _apply_mechanical 成批机械删行；调用方按
    「判定基准不可得」跳过悬空类扫描/自修并转待人工（口径对齐
    knowledge_backfill.build_chain_index 的目录列举失败防护）。
    """
    adir = Path(project_root) / "spec" / "archive"
    if not adir.is_dir():
        return set()
    try:
        return {p.name for p in adir.iterdir() if p.is_dir()}
    except OSError:
        return None


def _source_base(src: str) -> str:
    """marker sources 项归一为蒸馏源基名，供与 ``_existing_archives`` 的基名
    集合及 changes/ 在盘目录比对。真相源契约里 sources 是全路径（两态：
    ``spec/archive/<名>`` 或 push 态 ``spec/changes/<名>``，core.knowledge
    校验器两前缀均合法，move-distill-trigger-to-push 3.5），基名在两态命名
    下一致（归档目录名带日期前缀的以改写后的全名比对），不归一直接比对会
    恒判悬空 → ``_clean_sources`` 把 sources 清空 → 校验报 marker 非法 →
    整轮机械自修被回滚。"""
    return Path(src.strip().rstrip("/")).name


def _source_target_exists(project_root: Path, src: str, archives: Optional[set]) -> bool:
    """sources 项指向的 SPEC 目录在两态下真实存在（move-distill-trigger-to-
    push 3.3 两态等价）。

    archive 态：基名命中 ``_existing_archives`` 在盘归档集合；push 态（归档
    改写 pass 之前）：``spec/changes/<基名>`` 在盘。两态任一成立即非悬空。
    候选原文溯源前缀（add-knowledge-inbox-pipeline 2.1）按 file 形态校验文件
    真实存在——校验器放行的前缀本判定必须同等放行，否则机械自修
    ``_clean_sources`` 会把合法 done/ 溯源当悬空剔除。
    """
    if src.startswith(INBOX_DONE_PREFIX):
        return (Path(project_root) / src).is_file()
    base = _source_base(src)
    if base in archives:
        return True
    return (Path(project_root) / "spec" / "changes" / base).is_dir()


def _archive_ref_bare(capture: str) -> str:
    """_ARCHIVE_REF_RE 捕获归一为可比对的归档基名：剥引号、尾随句点与 .md
    后缀（捕获字符类含 ``.``，正文以句点收尾或带 .md 后缀时直接对基名集合
    比对即误判悬空）。归一逻辑单点化：悬空判定与「行内是否仍有有效引用」
    复核共用，避免两处口径漂移。"""
    name = capture.strip("\"'`")
    bare = name.rstrip(".")
    if bare.endswith(".md"):
        bare = bare[: -len(".md")]
    return bare


def _trailing_ws_dirty(ln: str) -> bool:
    """行尾是否带需清理的脏空白。

    Markdown 行尾恰好两个空格是硬换行语义（可见内容形态，非脏空白）：格式
    扫描对其豁免、机械清理原样保留；其余尾随空白（单个空格、3 个及以上连续
    空格、制表符等）按脏空白扫描与剥除。硬换行豁免只适用于有内容的行——
    整行仅两个空格的纯空白行不含任何可见内容、无硬换行语义可言，统一按脏
    空白清理。扫描与清理共用同一判定，避免出现「扫得出修不掉」的永久挂起
    格式页。
    """
    if not ln.strip():
        # 纯空白行：非空（rstrip 后为空但原行有字符）即脏空白，不享硬换行豁免
        return bool(ln)
    tail = ln[len(ln.rstrip()) :]
    return tail not in ("", "  ")


def _example_spans(text: str) -> list[tuple[int, int]]:
    """示例语境 span（全文偏移区间）：`` ``` `` 围栏代码块（code-review
    920740baaa51）、行内代码 span（同上）、行首 ≥4 空格缩进行（markdown
    缩进代码块语境，code-review 15114af013d3）。判定单源化供两侧共用：
    扫描侧 _scan_pages 的 marker sources 悬空判定据此跳过示例 marker，修复
    侧 _apply_mechanical._clean_sources 的 sources 剔除据此豁免——任一侧
    单独把格式示例 marker 当真，都会走向「扫描报悬空、修复侧豁免保留原值」
    的逐日重复待人工（pending_manual 永不收敛）。行内 span 字符类不含反引号
    与换行、不跨行，全文收集偏移区间与扫描侧逐行应用等价。命中粒度为
    「marker 起点落进示例 span」（s <= start < e），两侧同款。注意未闭合
    围栏不在本判定内：那是两侧各自的保守门（无法确认区域时扫描照报、
    修复跳过转人工，属有意设计的转人工路径）。"""
    return [
        (fm.start(), fm.end()) for fm in _FENCED_BLOCK_RE.finditer(text)
    ] + [(im.start(), im.end()) for im in _INLINE_CODE_RE.finditer(text)] + [
        (im.start(), im.end()) for im in re.finditer(r"(?m)^ {4}[^\n]*", text)
    ]


def _has_unclosed_fence(text: str) -> bool:
    open_len = 0
    for ln in text.splitlines():
        stripped = ln.lstrip(" ")
        run = len(stripped) - len(stripped.lstrip("`"))
        if open_len:
            if run >= open_len and not stripped[run:].strip():
                open_len = 0
            elif "```" in stripped:
                return True
        elif run >= 3 and "```" not in stripped[run:]:
            open_len = run
        elif run >= 3 or "```" in ln:
            return True
    return bool(open_len)


def _scan_pages(project_root: Path) -> dict:
    """五类病灶中的页级扫描：悬空溯源（①② 机械）、超行数（报告）、格式。"""
    unreadable: list[str] = []  # 报告：单页读取失败（盘面已变），转待人工
    pages = _collect_pages(project_root, unreadable)
    archives = _existing_archives(project_root)
    if archives is None:
        # 归档目录列举失败（fail-open 降级，见 _existing_archives）：登记
        # unreadable 转待人工，悬空溯源检测本轮整体跳过，防误判成批删行。
        unreadable.append(
            "spec/archive：归档目录列举失败（目录在盘但不可读），"
            "悬空溯源扫描本轮跳过转待人工"
        )
    dangling_pages: list[dict] = []  # 机械：页 rel → 待删行/待删 sources
    dangling_suspect: list[str] = []  # 报告：带尾缀（句点/.md）疑似悬空引用、行内混排有效引用的悬空行，不机械删行
    overcap: list[dict] = []  # 报告：超 150 行
    format_pages: list[str] = []  # 机械：尾随空白/缺 EOF 换行
    no_marker: list[str] = []  # 报告：能力页 marker 缺失/不可解析（待人工）
    for page in pages:
        text = page["text"]
        lines = text.splitlines()
        if len(lines) > LINE_CAP:
            overcap.append({"rel": page["rel"], "lines": len(lines)})
        is_capability = "/domains/" in page["rel"] and Path(page["rel"]).name != "_domain.md"
        marker = _parse_marker(text)
        if is_capability and marker is None:
            no_marker.append(page["rel"])
        # 悬空溯源：marker sources + 正文 spec/archive 引用
        drop_lines: list[int] = []
        drop_texts: dict[int, str] = {}  # 各待删行扫描时刻文本，删行前复核防快照错位
        missing_sources: list[str] = []
        if archives is not None:
            # 全量 marker 口径（code-review 93def3c76680）：修复侧 _clean_sources
            # 经 _MARKER_RE.sub 作用于页内全部 marker，扫描侧若只取首个 marker
            # （_parse_marker 仅 search 首个）的 sources，首个合法而后续 marker
            # 悬空且页内无悬空引用行时页面不进 dangling_pages，该悬空溯源既不
            # 被剔除也不转待人工。finditer 逐 marker 解析（同一 _parse_marker
            # 截断防御生效）并合并 missing_sources，与修复侧全量作用域对齐；
            # 各 marker 按自身 origin 分流，判定单源 _source_target_exists 不变。
            # 示例语境 marker 跳过悬空判定（item 18a51ab58217，与修复侧
            # _clean_sources 豁免单源 _example_spans）：围栏/行内/缩进里以
            # 格式示例形态书写的 marker 不是真实溯源，判悬空会落入「机械段
            # 示例豁免原样保留 → sources 全悬空保留原值待人工」的逐日重复
            # 误报，pending_manual 永不收敛；行级悬空扫描已对同三类语境剔除
            # （下方 fence_lines 整行豁免、_INLINE_CODE_RE 逐行剔除、缩进行
            # 降级 dangling_suspect），marker 段口径对齐。
            example_spans = _example_spans(text)
            for mk in _MARKER_RE.finditer(text):
                if any(s <= mk.start() < e for s, e in example_spans):
                    continue
                fields = _parse_marker(mk.group(0))
                if not fields or not fields.get("sources"):
                    continue
                names = [s for s in re.split(r"[,，]", fields["sources"]) if s]
                if (fields.get("origin") or "archive") == "prehistoric":
                    # 史前页 sources 是 git 区间锚点（origin=prehistoric，core.knowledge
                    # 校验器支持，无对应归档目录）：按锚点形态校验，与
                    # validate_knowledge 的 prehistoric 分支同口径（起始 ref 是否可解析
                    # 由校验器带预算降级处理，扫描侧不查）。仍按归档基名比对会把每个
                    # 合法锚点判悬空，_apply_mechanical 保留原值后逐日产「marker
                    # sources 全部悬空待人工」误报并推高 pending_manual。
                    missing_sources.extend(
                        s for s in names if not _GIT_ANCHOR_RE.match(s.strip())
                    )
                else:
                    # 两态等价（move-distill-trigger-to-push 3.3）：sources 指向
                    # archive/ 在盘目录或 changes/ 在盘目录均非悬空
                    missing_sources.extend(
                        s for s in names
                        if not _source_target_exists(project_root, s, archives)
                    )
        # marker 跨度行不进 drop_lines（code-review 0b78fcd778e3）：marker 的
        # sources 项是全路径（archive 态 ``spec/archive/<名>``、push 态
        # ``spec/changes/<名>``），归档目录被删后 marker 行自身就会命中
        # _ARCHIVE_REF_RE；若
        # 按行删除会把 marker（或其 sources 字段）整行移除，validate_knowledge
        # 随即报「marker 缺失/字段非法」新违规，run_audit 的提交闸门会把本轮
        # 全部机械修复回滚。marker 行的 sources 悬空剔除只交给
        # _apply_mechanical._clean_sources 按字段粒度处理（sources 全悬空保留
        # 原值转待人工的防御才真正可达）。
        marker_lines: set[int] = set()
        # 全量 marker 跨度（code-review 6b2488580114）：_apply_mechanical 的
        # _MARKER_RE.sub(_clean_sources, ...) 作用于页内全部 marker，豁免集若
        # 只收首个 marker，第二个 marker 所在行命中的悬空引用会整行删掉该
        # marker 及其 sources 溯源——两处口径对称要求 finditer 逐个收集跨度行。
        for mk in _MARKER_RE.finditer(text):
            marker_lines.update(
                range(
                    text.count("\n", 0, mk.start()),
                    text.count("\n", 0, mk.end()) + 1,
                )
            )
        # 围栏块覆盖行整行豁免（含围栏行自身）：跨度按与 _check_links 同款
        # 非贪婪配对在全文定位；行内代码 span 逐行剔除（``[^`\n]`` 不跨行，
        # 逐行应用与全文应用等价），命中行只按剔除后的残留文本匹配。
        fence_lines: set[int] = set()
        for fm in _FENCED_BLOCK_RE.finditer(text):
            for li in range(
                text.count("\n", 0, fm.start()),
                text.count("\n", 0, fm.end()) + 1,
            ):
                fence_lines.add(li)
        # 未闭合围栏保守门（code-review e8d1b173fd98）：_FENCED_BLOCK_RE 非贪
        # 婪自左配对，未配对围栏之后的正文
        # 不进 fence_lines、仍参与下方悬空判定——若该正文是代码示例且引用了
        # 真实不存在的归档名（行内无有效引用混排），会进 drop_lines 被
        # _apply_mechanical 删行并随 audit fix 自动提交，误删内容只能靠 git
        # 历史找回（core/knowledge.py 对同款配对行为的豁免标记只针对死链检查
        # 方向，不覆盖本车道机械删行方向）。按行扫描跟踪围栏开合判定未闭合
        # （行内/围栏内出现 ``` 亦视为机械配对不可信）：存在未闭合围栏时本页
        # 不做机械删行，命中的悬空引用整页降级 dangling_suspect 报告项转人工。
        unpaired_fence = _has_unclosed_fence(text)
        for i, ln in enumerate(lines):
            if i in marker_lines or i in fence_lines:
                continue
            if archives is None:
                # 归档目录不可读（见上方 fail-open 降级）：正文归档引用的悬空
                # 判定基准不可得，本轮跳过，防误判成批删行。
                continue
            ln_scan = _INLINE_CODE_RE.sub("", ln)
            # 缩进代码块行降级（code-review 15114af013d3）：markdown 四空格
            # 缩进代码块行不进 fence_lines（_FENCED_BLOCK_RE 只认 ``` 围栏），
            # 示例中引用的归档名按普通正文参与悬空判定并进 drop_lines 被机械
            # 删行。缩进是否示例语境（代码块 vs 列表续行）机械上不可分，命中的
            # 缩进行不删行，降级 dangling_suspect 转待人工核实（与未闭合围栏
            # 保守门同款处置，保持不误删并保住召回）。
            indent_hit = (
                ln.startswith("    ") and _ARCHIVE_REF_RE.search(ln_scan)
            )
            if indent_hit:
                dangling_suspect.append(
                    f"{page['rel']}：缩进代码块行（行首 ≥4 空格）命中归档引用"
                    f"（疑似格式示例语境），不机械删行待人工核实："
                    f"{indent_hit.group(0)}"
                )
                continue
            for m in _ARCHIVE_REF_RE.finditer(ln_scan):
                name = m.group(1)
                # 捕获字符类含 ``.``：正文以 ASCII 句点收尾会捕获尾点、
                # ``spec/archive/foo.md`` 会带 .md 后缀，直接对归档基名集合
                # （无点号/无 .md）比对即误判悬空 → _apply_mechanical 把整行
                # 删除并随 audit fix 自动提交，误删内容只能靠 git 历史找回。
                # 归一（剥尾随点号与 .md 后缀）后再比对：归一后命中视为有效
                # 引用；仍不中且捕获带上述尾缀（标点污染与真悬空不可分）时
                # 降级为报告项，不做机械删行。
                bare = _archive_ref_bare(m.group(1))
                if bare in archives:
                    continue
                if name != bare:
                    dangling_suspect.append(
                        f"{page['rel']}：正文 spec/archive 引用带尾缀（句点/.md），"
                        f"疑似悬空待人工核实：{m.group(0)}"
                    )
                    continue
                # 行内混排复核（code-review 7fba6f2868ca）：命中真悬空引用不直接
                # 整行删——同一行混排「有效归档引用 + 悬空引用」时整行删除会连带
                # 删除仍指向现存归档的引用及其周边正文（随 audit fix 自动提交，
                # 只能靠 git 历史找回）。行内存任一有效引用即不整行删，降级为
                # dangling_suspect 报告项转人工核实，与 marker sources 悬空的
                # 字段粒度口径一致（_clean_sources 保留原值不机械清空）。
                if any(
                    _archive_ref_bare(m2.group(1)) in archives
                    for m2 in _ARCHIVE_REF_RE.finditer(ln_scan)
                ):
                    dangling_suspect.append(
                        f"{page['rel']}：正文行混排有效归档引用与悬空引用"
                        f"（{m.group(0)}），不整行删待人工核实"
                    )
                    break
                if unpaired_fence:
                    dangling_suspect.append(
                        f"{page['rel']}：页内代码围栏未闭合，"
                        f"悬空引用疑似位于围栏区域，不机械删行待人工核实："
                        f"{m.group(0)}"
                    )
                    break
                drop_lines.append(i)
                drop_texts[i] = ln
                break
        if missing_sources or drop_lines:
            dangling_pages.append(
                {
                    "rel": page["rel"],
                    "path": page["path"],
                    "drop_lines": drop_lines,
                    "drop_texts": drop_texts,
                    "missing_sources": missing_sources,
                }
            )
        # 格式违规（机械可修）：行尾脏空白 / 文件缺结尾换行（行尾恰好两个空格
        # 属 Markdown 硬换行语义，_trailing_ws_dirty 豁免，机械清理同样保留）
        if any(_trailing_ws_dirty(ln) for ln in lines) or (
            text and not text.endswith("\n")
        ):
            format_pages.append(page["rel"])
    return {
        "pages": pages,
        "dangling": dangling_pages,
        "dangling_suspect": dangling_suspect,
        "overcap": overcap,
        "format": format_pages,
        "no_marker": no_marker,
        "unreadable": unreadable,
    }


def _adr_entry_status(text: str) -> Optional[str]:
    """ADR 条目头部状态：Superseded by: 在场 → superseded；status: 行次之。

    与 core.knowledge 校验器同口径（code-review 21abbfe8e1c8）：只在
    「## Context」（core.knowledge 的 _ADR_BODY_SPLIT 切分标记）之前的头部段
    做状态判定，无该段时头部段退化为全文（同 str.split 切分语义）。正文引用
    其他 ADR 状态、示例片段出现的状态字样不参与 adr/index.md 的机械对齐。

    优先级与校验器刻意不同（code-review 184a191a2c8a）：core.knowledge 以
    status: 行优先裁决（仅 status=superseded 时才要求 Superseded by），本函数
    把 Superseded by 在场视为更强的超脱证据、压过 status: 行——status:
    accepted 却残留 Superseded by: ADR-xxx 的自相矛盾存量 ADR，校验器按
    accepted 裁决（且不校验该目标存在），本车道按 superseded 机械对齐
    adr/index.md，两车道结论相反属有意为之：机械对齐取更强的超脱证据。
    「同口径」仅指头部段判定范围，不覆盖优先级；该结论漂移只在自相矛盾
    存量 ADR 上出现，正常契约文件两车道结论一致。
    """
    header = text.split("## Context", 1)[0]
    if re.search(r"^Superseded by:", header, re.MULTILINE | re.IGNORECASE):
        return "superseded"
    m = re.search(
        r"^status:\s*(accepted|superseded|retired)\b", header, re.MULTILINE | re.IGNORECASE
    )
    return m.group(1).lower() if m else None


def _adr_status_slot(ln: str) -> Optional[tuple[int, int, str]]:
    """定位 ADR index 行的状态槽位，返回 ``(start, end, 小写状态词)``；无则 None。

    状态比对与改写都必须锚定状态槽位本身：整行首次出现的匹配会被编号链接
    slug 或标题/摘要里的 accepted/superseded 字样抢走——比对错位、改写污染
    标题，且大写形式能被忽略大小写的匹配命中，比对/回写仍须以规范小写形
    为准。
    - 表格行（``|`` 分列）：状态列整列即状态词（真实 index 列序「编号、状态、
      摘要」），取内容恰为 accepted/superseded 的列；
    - 非表格行（列表项「— accepted」尾缀形态）：状态词缀在行尾——取整行
      **末次**出现，且要求其后仅剩行尾空白（后缀锚定）；锚不上行尾（描述
      正文再次出现状态词，如「- ADR-015 accepted（早期曾记 superseded）」）
      返回 None 跳过比对/改写，避免按末次出现误改人工摘要，同理避开标题用词。

    匹配直接在原行/原列上做（``_STATUS_WORD_RE`` 为 IGNORECASE，code-review
    207f63fc872e）：先 ``lower()`` 再取偏移，会在 str.lower() 变长字符
    （如 U+0130 "İ"）下与原行错位，替换切片落在错误位置、污染标题/摘要列。
    group(1) 仍对齐为规范小写形返回，与 ``_adr_entry_status``/expected 的
    比对口径不变。
    """
    if "|" in ln:
        offset = 0
        for col in ln.split("|"):
            if col.strip().lower() in ("accepted", "superseded", "retired"):
                m = _STATUS_WORD_RE.search(col)
                return (offset + m.start(), offset + m.end(), m.group(1).lower())
            offset += len(col) + 1
        return None
    matches = list(_STATUS_WORD_RE.finditer(ln))
    if not matches:
        return None
    m = matches[-1]
    # 状态词缀必须锚在行尾（其后仅剩空白）：末次出现若落在描述正文（如
    # 「- ADR-015 accepted（早期曾记 superseded，已更正）」），槽位会指向
    # 摘要词，机械对齐将把人工摘要改写成 expected 状态词。锚不上行尾返回
    # None 跳过比对/改写（该行状态对齐交人工），不按末次出现盲取。
    if ln[m.end():].strip():
        return None
    return (m.start(), m.end(), m.group(1).lower())


def _adr_file_exists(adr_dir: Path, name: str) -> bool:
    """ADR-\\d{3} 引用在盘上的存在性：精确名或 slug 形态前缀文件
    （如 ADR-015-add-knowledge-atlas.md）任一命中即算在盘。只按精确名比对会
    把 slug 命名的真实文件判成断链（ADR-015/019/034 三条永久误报实况）。"""
    if (adr_dir / f"{name}.md").is_file():
        return True
    return any(adr_dir.glob(f"{name}-*.md"))


def _scan_adrs(project_root: Path) -> dict:
    """ADR 病灶：supersede 链断裂（报告）、index 状态与条目头不一致（机械对齐）、
    ADR 目录未提交改动（报告，不按条目状态过滤）。"""
    adr_dir = Path(project_root) / KNOWLEDGE_DIR / "adr"
    broken_chain: list[str] = []
    status_mismatch: list[dict] = []
    entry_status: dict[str, str] = {}
    unreadable: list[str] = []  # 报告：ADR 条目/index 读取失败（盘面已变），转待人工
    if adr_dir.is_dir():
        for path in sorted(adr_dir.glob("ADR-*.md")):
            # 扫描后盘面已变（文件不可读/已删除）时按待人工登记并跳过该条目，
            # 不让 OSError 穿出 run_audit 令当日体检反复失败（对齐
            # _apply_mechanical 的「盘面已变转待人工」口径，code-review f0f346fad076）。
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                unreadable.append(
                    f"{path.stem}：盘面已变（文件不可读或已删除），ADR 状态扫描转待人工"
                )
                continue
            mm = re.match(r"ADR-(\d{3})", path.stem)
            name = f"ADR-{mm.group(1)}" if mm else path.stem
            # 断链检测与 _adr_entry_status 同口径：只在「## Context」之前的
            # 头部段做 Superseded by 判定（code-review 3cfb74a6a4de），正文
            # 示例/引用片段行首出现的同款字样不参与断链报告，防 report-only
            # 人工仲裁噪音。
            header = text.split("## Context", 1)[0]
            m = re.search(r"^Superseded by:\s*(ADR-\d{3})", header, re.MULTILINE | re.IGNORECASE)
            if m and not _adr_file_exists(adr_dir, m.group(1)):
                broken_chain.append(f"{path.stem} 的 Superseded by 指向不存在的 {m.group(1)}")
            status = _adr_entry_status(text)
            if status:
                entry_status[name] = status
    index_path = adr_dir / "index.md" if adr_dir.is_dir() else None
    if index_path and index_path.is_file():
        # 同条目口径：index 读取失败转待人工，状态对齐本轮跳过（code-review f0f346fad076）。
        try:
            index_lines = index_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            unreadable.append(
                "adr/index.md：盘面已变（文件不可读或已删除），索引状态对齐转待人工"
            )
            index_lines = []
        for i, ln in enumerate(index_lines):
            nm = _ADR_NAME_RE.search(ln)
            slot = _adr_status_slot(ln)
            if not nm or not slot:
                continue
            name = f"ADR-{nm.group(1)}"
            expected = entry_status.get(name)
            if expected and expected != slot[2]:
                status_mismatch.append(
                    {"line_no": i, "name": name, "wrong": slot[2], "expected": expected}
                )
    adr_dirty: list[str] = []
    try:
        proc = subprocess.run(
            # --no-optional-locks（code-review item acd15d6a3e0c，对齐
            # core.knowledge._git_status_paths 既有纪律）：本扫描在 audit 车道
            # （持蒸馏锁）与归档主线程 git add/commit 并发，status 的机会式
            # 索引刷新会短暂持有 index.lock——撞锁退出非零时 adr_dirty 静默
            # 为空漏报一轮，本侧索引刷新亦可能干扰并发写。只读快照不应写索引。
            ["git", "--no-optional-locks", "status", "--porcelain", "--",
             f"{KNOWLEDGE_DIR}/adr"],
            cwd=str(project_root),
            capture_output=True,
            text=True,
            # 固定 UTF-8 + replace（仓库 subprocess 惯例）：text=True 缺省走
            # locale strict 解码，ADR 目录混入非 UTF-8 文件名时
            # UnicodeDecodeError 会穿透本函数与 run_audit，令当日体检与语义
            # 转写整体停摆且每 300s 检查点恒失败刷屏。
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            adr_dirty = [
                ln for ln in proc.stdout.strip().splitlines() if ln.strip()
            ]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {
        "broken_chain": broken_chain,
        "status_mismatch": status_mismatch,
        "adr_dirty": adr_dirty,
        "unreadable": unreadable,
    }


def _rule_lines(text: str) -> list[str]:
    """提取标题文本含「规则」子串的二级标题段下的列表项行（子串开关扫描状态，
    无「唯一二级标题段」回退：其他命名二级标题段不纳入，标题含「规则」子串的
    其他段落照扫——误报由转写 run 判无矛盾零改动收场）。"""
    lines = text.splitlines()
    rules: list[str] = []
    in_rules = False
    for ln in lines:
        if ln.startswith("## "):
            in_rules = "规则" in ln
            continue
        if ln.startswith("# "):
            in_rules = False
        if in_rules and re.match(r"^\s*[-*]\s+", ln):
            rules.append(re.sub(r"^\s*[-*]\s+", "", ln).strip())
    return rules


def _normalize_rule(line: str) -> str:
    return re.sub(r"[^0-9a-zA-Z一-鿿]", "", line)


def _scan_semantic(pages: list[dict]) -> list[dict]:
    """矛盾/重复初筛（宁松勿紧）：同主题词不同数值 → 矛盾候选；跨页近似/相同
    规则 → 重复候选。LLM 在转写 run 里终判，误报由「判无矛盾」零改动收场。
    返回全部候选（不截断）：单轮转写条数上限由 run_audit 按 MAX_SEMANTIC_RUNS
    截断，并把溢出候选转入待人工明细，不在本函数静默丢弃。"""
    entries: list[dict] = []
    for page in pages:
        for rule in _rule_lines(page["text"]):
            norm = _normalize_rule(rule)
            if len(norm) < 4:
                continue  # 过短碎片（如「禁止。」）不参与配对
            subject = re.split(r"[：:]", rule, maxsplit=1)[0]
            digits = tuple(re.findall(r"\d+(?:\.\d+)?", rule))
            entries.append(
                {
                    "page": page["rel"],
                    "rule": rule,
                    "norm": norm,
                    "subject": _normalize_rule(subject)[:12],
                    "digits": digits,
                }
            )
    findings: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    # [fenix-ignore:1a3eaa1a3dc9] 规模敏感性提示非现行缺陷（页数受 150 行硬顶约束）；建议的 (subject, digits) 桶化不可证语义等价——same_text 配对不要求同 subject（_normalize_rule 剥冒号，"限速：60" 与 "限速 60" 同 norm 异 subject）、fuzzy_dup 亦不要求同 subject，按该键建桶会漏配对，全量等价桶化需 norm/subject/digits 三族键加配对序复原，非低风险局部改动。
    for i, a in enumerate(entries):
        for b in entries[i + 1 :]:
            if a["page"] == b["page"] and a["norm"] == b["norm"]:
                continue  # 同页逐字重复不算病灶
            same_text = a["norm"] == b["norm"]
            similar = (
                a["norm"] != b["norm"]
                and a["subject"]
                and a["subject"] == b["subject"]
                and a["digits"]
                and b["digits"]
                and a["digits"] != b["digits"]
            )
            fuzzy_dup = (
                not same_text
                and a["page"] != b["page"]
                and a["digits"]
                and b["digits"]
                and a["digits"] == b["digits"]
                and difflib.SequenceMatcher(None, a["norm"], b["norm"]).ratio() >= 0.9
            )
            kind = None
            if same_text and a["page"] != b["page"]:
                kind = "duplicate"
            elif similar:
                kind = "contradiction"
            elif fuzzy_dup:
                kind = "duplicate"
            if kind is None:
                continue
            pair = tuple(sorted([a["page"] + "|" + a["rule"], b["page"] + "|" + b["rule"]]))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            findings.append(
                {
                    "kind": kind,
                    "a": {"page": a["page"], "rule": a["rule"]},
                    "b": {"page": b["page"], "rule": b["rule"]},
                }
            )
    findings.sort(key=lambda f: (f["kind"], f["a"]["page"], f["b"]["page"]))
    return findings


# ── 分级处置 ─────────────────────────────────────────────────────────────


def _apply_mechanical(
    project_root: Path, scan: dict
) -> tuple[list[str], list[str], set[str], dict[str, int]]:
    """执行机械自修（悬空溯源行/越界 sources、格式、ADR index 状态对齐），
    返回 ``(修复明细, 待人工明细, 实际改写页 relpath 集合, 分类修复计数)``：
    前者只收确实完成改写的条目（修复明细与提交摘要的共同依据），槽位定位
    失败等无法机械处置的场景
    入后者转待人工；relpath 集合只收盘上发生实际改写的文件（仅 sources 全悬空
    保留原值转待人工、无其他改写的页不在其中；混合场景删行页在内，悬空
    sources 保留原值部分另行转待人工），供「本批已纠偏页」判定使用；分类计数
    按 dangling/format/adr 键统计各类修复条数（提交摘要直接消费，不对明细
    文案做子串匹配，文案措辞变更不再导致摘要错计）。
    只写 spec/knowledge/ 内文件。"""
    archives = _existing_archives(project_root)
    fixed: list[str] = []
    manual: list[str] = []
    rewritten: set[str] = set()
    cats = {"dangling": 0, "format": 0, "adr": 0}
    if archives is None:
        # 归档目录列举失败（fail-open 降级，见 _existing_archives）：悬空溯源
        # 判定基准不可得，本段机械自修整体跳过转待人工，防误判成批删行。
        manual.append(
            "spec/archive：归档目录列举失败（目录在盘但不可读），"
            "悬空溯源机械自修本轮跳过转待人工"
        )
    dangling_items = scan["dangling"] if archives is not None else []
    # [fenix-ignore:9c26e33a4a68] 病灶快照已在 run_audit 蒸馏锁内采集，扫描与删行同临界区，并发蒸馏 run 无法在两者之间插写错位行号。
    for item in dangling_items:
        # 页文件在扫描快照后被外部删除/权限变化（锁外人工与 git 操作不受蒸馏
        # 锁约束）时 read_text 抛 OSError 穿出 run_audit，整轮体检中止、日戳不
        # 落盘、后续每个检查点重复失败。读不到按「盘面已变、转待人工」计入
        # manual 明细，不中断本轮机械修复与其余页面处置（对齐 _page_text_by_rel
        # 的 is_file 防护口径）。
        # 读入走 strict 辅助（code-review cbd86b36d5c1）：非 UTF-8 页不整页回写
        orig_text = (
            _read_text_for_rewrite(item["path"]) if item["path"].is_file() else None
        )
        if orig_text is None:
            manual.append(
                f"{item['rel']}：盘面已变（文件不可读、已删除或非 UTF-8 编码），"
                "悬空溯源转待人工"
            )
            continue
        lines = orig_text.splitlines()
        drop = set(item["drop_lines"])
        # 旧扫描载荷可能缺 drop_texts（键缺失按失配处理，fail-closed 转待人工）
        drop_texts = item.get("drop_texts", {})
        # 快照一致性复核（code-review e69e4b1bba4a，对齐 ADR 段「槽位定位失败
        # 不盲改」口径）：drop_lines 是扫描时刻行号，扫描与删行之间隔着 validate
        # / dirty 子进程窗口，锁外人工与 git 操作不受蒸馏锁约束——窗口内插行/
        # 删行会使行号指向错位内容，按行号盲删即删错行并随 audit fix 自动提交。
        # 逐条比对行内容与扫描时捕获文本，任一失配（含行号越界）即按「盘面已变」
        # 转待人工，不做机械删行；上方 OSError 防御（文件不可读/已删除）保持不变。
        drift = any(
            i < 0 or i >= len(lines) or drop_texts.get(i) != lines[i] for i in drop
        )
        if drift:
            manual.append(
                f"{item['rel']}：盘面已变（悬空溯源行相对扫描快照已漂移），悬空溯源转待人工"
            )
            continue
        kept = [ln for i, ln in enumerate(lines) if i not in drop]
        text = "\n".join(kept)
        # EOF 补齐只还原 join 丢失掉的原有结尾换行（code-review bace0eaa641d）：
        # 本就缺 EOF 换行的页不在删行段补齐——该页必命中 scan["format"]，由下方
        # 格式段统一补齐并按 format 计数。若在此无条件补 \n，纯保留场景（drop 空
        # + sources 全悬空保留原值、无引用行可删）的 text 恒 != orig_text，下方
        # 「无实际改写」防御失守：页面被写盘并产出「删除悬空溯源 0 行」的误导
        # 计数、cats["dangling"] 虚增，真实 EOF 修复被误归因 dangling。混合场景
        # （drop 非空且缺 EOF 换行）删行落盘后由格式段补齐，两类修复各归其类。
        if text and orig_text.endswith("\n"):
            text += "\n"

        removed_sources = 0
        # sources 全悬空保留原值的 marker（kept_names 为空且原名单非空）逐
        # marker 累计其悬空项数：悬空段收尾按 marker 粒度判定「保留未处置需
        # 转待人工」并取其和为文案计数，不以整页 removed_sources /
        # missing_sources 聚合近似（多 marker 页会被部分剔除的 marker 掩蔽）。
        kept_empty_markers: list[int] = []

        # 示例语境豁免（code-review 920740baaa51 围栏/行内 + 15114af013d3
        # 缩进，对齐扫描侧行级剔除口径与未闭合围栏保守门 e8d1b173fd98）：
        # sources 剔除只对真实 marker 执行——三类示例语境（围栏代码块/行内
        # 代码 span/四空格缩进行）中的「格式示例」marker 原样保留，防「真实
        # 存在归档 + 不存在名」混排示例被误改写并随 audit fix 自动提交（误删
        # 内容只能靠 git 历史找回）。语境判定单源 _example_spans，与扫描侧
        # marker sources 悬空判定共用同一实现，两车道口径不漂移。
        example_spans = _example_spans(text)
        unpaired_fence = _has_unclosed_fence(text)

        def _clean_sources(mm: re.Match) -> str:
            nonlocal removed_sources
            if unpaired_fence or any(s <= mm.start() < e for s, e in example_spans):
                # 存在未闭合围栏时无法确认匹配不在围栏区域（保守门，与扫描侧
                # 删行段同款）：跳过该 marker 的 sources 剔除，悬空项转待人工。
                return mm.group(0)
            fields = mm.group(1)
            sm = re.search(r"sources=([^\s]+)", fields)
            if not sm:
                return mm.group(0)
            names = [s for s in re.split(r"[,，]", sm.group(1)) if s]
            # origin 分流（code-review b5335cc8c8bc，与扫描侧 missing_sources
            # 判定同款分支）：prehistoric 页 sources 是 git 区间锚点，
            # _source_target_exists 对 ``git:<ref>-..<日期>`` 形态恒判悬空——
            # 锚点与真实归档路径混排时 kept_names 非空，合法锚点被剔除、marker
            # 被改写并随 audit fix 自动提交（溯源锚点只能靠 git 历史找回）。
            # prehistoric 页按 _GIT_ANCHOR_RE 形态放行锚点（与 validate_knowledge
            # prehistoric 分支同口径），仅对非锚点项做两态存在性剔除。
            om = re.search(r"origin=(\S+)", fields)
            if om and om.group(1) == "prehistoric":
                kept_names = [
                    s for s in names
                    if _GIT_ANCHOR_RE.match(s.strip())
                    or _source_target_exists(project_root, s, archives)
                ]
            else:
                # 两态等价（move-distill-trigger-to-push 3.3，与 _scan_pages 同一
                # 判据单源 _source_target_exists）：archive/ 或 changes/ 在盘均保留
                kept_names = [
                    s for s in names
                    if _source_target_exists(project_root, s, archives)
                ]
            if not kept_names:
                # sources 全悬空时保留原值不剔除：清空会产出 ``sources=`` 空值，
                # marker 字段正则要求非空，校验将报「marker 字段非法」——该字符
                # 串不在修复前违规快照里，属本轮新违规，会令整轮机械自修被回滚；
                # 保留原值时悬空 sources 违规已在对基快照里，不会拦截提交。
                if names:
                    kept_empty_markers.append(len(names))
                return mm.group(0)
            removed = len(names) - len(kept_names)
            if not removed:
                # 无剔除时原样返回：marker 契约允许跨行/空白排版差异（_MARKER_RE
                # \s* 宽松前缀 + DOTALL），重建单行规范形态会把仅排版差异当改写，
                # 触发写盘并产出「删除悬空溯源 0 行」的误导计数。
                return mm.group(0)
            removed_sources += removed
            new_fields = fields[: sm.start(1)] + ",".join(kept_names) + fields[sm.end(1) :]
            return f"<!-- knowledge: {new_fields}-->"

        text = _MARKER_RE.sub(_clean_sources, text)
        # 保留未处置的悬空项计数：kept_empty_markers 非空时取其和（marker
        # 粒度保留数，剔除项不计入）；为空时回退整页 missing_sources——含未
        # 配对围栏保守门跳过的 marker（闭包未解析其 sources），该场景无任何
        # marker 被改写，整页悬空项全部保留原值，页计数即保留数。
        dangling_kept = (
            sum(kept_empty_markers)
            if kept_empty_markers
            else len(item["missing_sources"])
        )
        all_dangling_msg = (
            f"{item['rel']}：marker sources 全部悬空（{dangling_kept} 项），"
            f"保留原值待人工处置"
        )
        if text == orig_text:
            # sources 全悬空保留原值且无悬空引用行可删：无实际改写，不写盘、
            # 不计修复明细，转待人工（补建归档目录或人工清理 sources）。
            manual.append(all_dangling_msg)
            continue
        atomic_write_text(item["path"], text)
        rewritten.add(item["rel"])
        fixed.append(
            f"{item['rel']}：删除悬空溯源 {len(drop)} 行"
            + (f"、剔除越界 sources {removed_sources} 项" if removed_sources else "")
        )
        cats["dangling"] += 1
        if item["missing_sources"] and (kept_empty_markers or removed_sources == 0):
            # 混合多 marker 页（悬空引用行已删 + 部分 marker sources 全悬空保留
            # 原值）：上面 fixed 只计删行，被保留的悬空 sources 当轮无留痕。
            # 判定按 marker 粒度的 kept_empty_markers（kept_names 为空且原名单
            # 非空，闭包内逐 marker 累计），不以 removed_sources == 0 整页聚合
            # 近似——同页另一 marker 部分悬空被剔除时 removed_sources > 0，
            # 全悬空保留的 marker 会被漏报、拖到下一轮体检（删行后 text 不再
            # 变化）才补出；kept_empty_markers 为空时回退 removed_sources == 0
            # （保守门跳过的 marker 未入累计，该场景无 marker 被改写，整页
            # 悬空项全部保留原值）。文案计数取上方 dangling_kept（marker
            # 粒度保留数），非整页 missing_sources 总数。
            manual.append(all_dangling_msg)
    for rel in scan["format"]:
        path = Path(project_root) / rel
        # 同悬空段口径：扫描后盘面已变（文件不可读/已删除）时转待人工，
        # 不让 OSError 中断本轮机械修复（code-review 00f39dd6903d）；读入走
        # strict 辅助（code-review cbd86b36d5c1），非 UTF-8 页不整页回写。
        text = _read_text_for_rewrite(path) if path.is_file() else None
        if text is None:
            manual.append(
                f"{rel}：盘面已变（文件不可读、已删除或非 UTF-8 编码），格式清理转待人工"
            )
            continue
        # 只剥脏行尾空白，保留恰好两个空格的 Markdown 硬换行（与扫描同口径）
        cleaned = "\n".join(
            ln.rstrip() if _trailing_ws_dirty(ln) else ln for ln in text.splitlines()
        )
        # join 恒丢原文本一个结尾换行：无条件补还原即补齐 EOF 病灶且不归一页尾空行
        if cleaned:
            cleaned += "\n"
        if cleaned != text:
            atomic_write_text(path, cleaned)
            rewritten.add(rel)
            fixed.append(f"{rel}：清理格式（行尾空白/EOF 换行）")
            cats["format"] += 1
    # ADR index 状态对齐（机械）：替换只作用于状态槽位跨度（_adr_status_slot
    # 按同一切列规则重定位），不碰标题/摘要列，大小写一律对齐为规范小写形
    index_path = Path(project_root) / KNOWLEDGE_DIR / "adr" / "index.md"
    mismatches = scan["adr"]["status_mismatch"]
    if mismatches and not index_path.is_file():
        # 盘面已变（code-review f31e367b49b2）：扫描时刻 index 在盘产出
        # status_mismatch、机械修复前被删除（或 is_file 探测失败）时，总闸
        # 直接跳过整段、无任何处置留痕。补登记转待人工，与悬空段/格式段的
        # 「盘面已变转待人工」及下方读取失败分支口径对齐。
        manual.append(
            "adr/index.md：盘面已变（文件不可读或已删除），索引状态对齐转待人工"
        )
    elif mismatches and index_path.is_file():
        # 同悬空段/格式段口径：扫描后盘面已变（文件不可读/已删除）时转待人工，
        # 不让 OSError 中断本轮机械修复（code-review 174ffbb6ce28）；读入走
        # strict 辅助（code-review cbd86b36d5c1），非 UTF-8 的 index 不整页回写。
        raw = _read_text_for_rewrite(index_path) if index_path.is_file() else None
        lines: Optional[list[str]] = raw.splitlines() if raw is not None else None
        if lines is None:
            manual.append(
                "adr/index.md：盘面已变（文件不可读、已删除或非 UTF-8 编码），"
                "索引状态对齐转待人工"
            )
        else:
            wrote = False
            for mm in mismatches:
                if not 0 <= mm["line_no"] < len(lines):
                    # 行号相对扫描快照越界（盘面已变行数增删）不盲索引，同槽位
                    # 定位失败口径转待人工而非计入机械修复。
                    manual.append(
                        f"adr/index.md：{mm['name']} 状态行号越界（盘面相对扫描快照已变），"
                        f"请人工对齐为 {mm['expected']}"
                    )
                    continue
                ln = lines[mm["line_no"]]
                # 行身份复核（code-review e0aa999f5a0a，对齐悬空段逐行内容复核
                # 口径）：行数不变的替换/平移会让 line_no 指向另一 ADR 的行，当前
                # 行编号与扫描记录的 name 对不上即「盘面已变」转待人工，不盲写
                # 状态槽位随 audit fix 自动提交。
                nm_now = _ADR_NAME_RE.search(ln)
                if nm_now is None or f"ADR-{nm_now.group(1)}" != mm["name"]:
                    manual.append(
                        f"adr/index.md：{mm['name']} 状态行身份失配（盘面相对扫描快照已漂移），"
                        f"请人工对齐为 {mm['expected']}"
                    )
                    continue
                slot = _adr_status_slot(ln)
                if slot is None:
                    # 状态槽位重定位失败（行内容相对扫描快照已变）不盲改，转待人工
                    # 而非计入机械修复。
                    manual.append(
                        f"adr/index.md：{mm['name']} 状态槽位定位失败，请人工对齐为 {mm['expected']}"
                    )
                    continue
                if slot[2] != mm["expected"]:
                    lines[mm["line_no"]] = ln[: slot[0]] + mm["expected"] + ln[slot[1] :]
                    wrote = True
                    fixed.append(
                        f"adr/index.md：{mm['name']} ADR 索引状态对齐为 {mm['expected']}"
                    )
                    cats["adr"] += 1
            if wrote:
                atomic_write_text(
                    index_path,
                    "\n".join(lines) + ("\n" if raw.endswith("\n") else ""),
                )
                rewritten.add(f"{KNOWLEDGE_DIR}/adr/index.md")
    return fixed, manual, rewritten, cats


# 提示词模板占位符（单次扫描按键查表替换，消除链式 replace 的顺序耦合）：
# context 注入的是两页全文，页面正文含 {{...}} 字面量时，链式替换会把先前
# 注入进来的字面量再替换成后页全文，提示词结构被打乱、冲突上下文串页——
# re.sub 回调一次扫描、替换值不重扫描，天然免疫顺序耦合。
_AUDIT_PROMPT_KEY_RE = re.compile(r"\{\{(\w+)\}\}")
_AUDIT_PROMPT_KEYS = ("FINDING_KIND", "CONTEXT_A", "CONTEXT_B")


def build_audit_prompt(
    kind: str, context_a: str, context_b: str, logger=None, project_root=None
) -> str:
    text = PROMPT_PATH.read_text(encoding="utf-8", errors="replace")
    values = dict(zip(_AUDIT_PROMPT_KEYS, (kind, context_a, context_b)))
    filled = _AUDIT_PROMPT_KEY_RE.sub(
        lambda m: values.get(m.group(1), m.group(0)), text
    )
    residual = sorted(
        {m.group(1) for m in _AUDIT_PROMPT_KEY_RE.finditer(text)} - set(values)
    )
    if residual:
        # 模板残缺（占位符拼写错误等）fail-open：未登记键原样保留照常出
        # prompt，WARNING 留痕不静默。
        (logger or null_logger()).warning(
            "knowledge",
            f"audit 转写提示词模板含未登记占位符（fail-open 原样保留）：{residual}",
        )
    # 产物语言注入段（add-locale-driven-artifacts-and-titles 1.3）：knowledge
    # 车道直接调 core.i18n（不反向依赖 prompt_builder），殿后追加；
    # project_root 缺省 None 按 zh 回退，段仍注入。
    from core.i18n import project_locale, t

    filled += "\n\n" + t("prompt.locale_artifact_language", project_locale(project_root))
    return filled


def _context_block(title: str, page: dict) -> str:
    return f"### {title}：`{page['page']}`\n\n冲突规则行：{page['rule']}\n\n<page>\n{page['text']}\n</page>\n"


def _page_path_in_kroot(project_root: Path, rel: str, log=None):
    """pages rel → 真相源目录内 Path；越界返回 None。

    越界复核单点（code-review d5bc5c28f74b，收口口径对齐
    _sync_disputed_annotations 的既有防御）：pages 源自疑点台账条目，台账是
    人工可编辑文件——rel 含 ``../`` 相对段或绝对形态越出 spec/knowledge/
    时拼路径会读到真相源之外的任意文件，哈希/提示词消费前一律复核。越界
    WARNING 留痕经 ``log``（缺席时 null_logger 静默降级——哈希/转写两消费
    通道无强制日志器在案）。
    """
    kroot = (Path(project_root) / KNOWLEDGE_DIR).resolve()
    path = Path(project_root) / rel
    try:
        path.resolve().relative_to(kroot)
    except (ValueError, OSError):
        (log or null_logger()).warning(
            "knowledge",
            f"audit 台账 pages 越出真相源目录（损坏或被篡改），"
            f"按越界页处理：{rel!r}",
        )
        return None
    return path


def _page_text_by_rel(project_root: Path, rel: str, log=None) -> str:
    """按 rel 现读盘上正文。``scan["pages"]`` 的 text 是 run_audit 开头的扫描
    快照，机械自修段可能已删改这些页面（悬空行剔除、格式清理）；转写 prompt
    必须与 LLM 实际要改的盘上内容一致，不得用旧快照拼上下文。rel 越出真相源
    目录（含 ``../`` 相对段/绝对形态，人工编辑或旧版本写坏）时按空正文处理
    （code-review d5bc5c28f74b）：哈希侧折算失配解冻重派、提示词侧不把真相
    源之外的任意文件全文注入转写 run 的 LLM 上下文。"""
    path = _page_path_in_kroot(project_root, rel, log=log)
    if path is None or not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


# spec/knowledge/ 未提交改动集合与按 rels 回滚两件工具已收敛为
# knowledge_backfill 单实现（code-review 0f0f5941025c / 36eb21ca1661 /
# 38ce9b967142）：本文件经 import 的 knowledge_dirty_files / discard_paths
# 复用，零改动判定与失败回滚的语义说明见该函数 docstring。

# ── 车道主入口 ───────────────────────────────────────────────────────────


def run_audit(
    project_root,
    logger=None,
    spawn: Optional[Callable] = None,
    config: Optional[dict] = None,
) -> dict:
    """audit 车道入口：扫描五类病灶 → 机械直修提交 / 语义转写 / 报告落盘。

    config 为 ``knowledge.*`` 配置（缺省 None 按 {} 回落缺省值，由
    knowledge_daily_check 挂载点透传）；语义项接入疑点台账
    （.fenix/knowledge_audit_findings.json）：no-conflict 按内容豁免跳派、
    同批快照滞后去重、连续两轮无确定性判定升级待人工。"""
    project_root = Path(project_root)
    log = logger or null_logger()
    cfg = ConfigLoader.get_knowledge_lane_config(config or {})
    core = load_knowledge_core()
    if core is None:
        log.warning(
            "knowledge",
            "audit 车道跳过：core.knowledge 不可用（前置 SPEC add-knowledge-atlas 未合并）",
        )
        return {"triggered": False, "ok": True, "reason": "knowledge-core-unavailable"}
    validate = core.validate_knowledge
    commit = resolve_commit(core)
    spawn = spawn or default_spawn(project_root)

    if not (project_root / KNOWLEDGE_DIR).is_dir():
        return {"triggered": False, "ok": True, "reason": "no-knowledge-dir"}

    counts = {
        "passed": 0,
        "fixed": 0,
        "rewritten": 0,
        "exempt": 0,
        "superseded": 0,
        "pending_manual": 0,
    }
    details: dict[str, object] = {
        "fixed": [],
        "rewritten": [],
        "manual": [],
        "no_conflict": [],
        "exempt": [],
        "superseded": [],
        "anchor_findings": [],
    }

    # 本批已纠偏页集合（2.3）：机械段提交涉及的页 + 语义段转写提交涉及的页。
    # 疑点规则行来自扫描开始快照，涉及页被纠偏后规则行已不代表盘上现状。
    remediated_pages: set[str] = set()

    # ── 机械自修（直修直提交） ──
    # 写段取蒸馏锁：与 DistillManager / run_backfill 共用 .fenix/knowledge-distill.lock
    # flock 单写者——audit 车道（Fenix Harness 主循环挂载，与 DistillManager 同进程）
    # 与归档事件触发的蒸馏 run 并发时，flock 对同进程第二个 fd 同样互斥，本段
    # 的回滚/提交与蒸馏 run 的放弃/提交串行，任一方的 discard 不再清掉对方刚
    # 写入且未提交的产出；写段内不经 DistillManager 任何加锁路径（validate 与
    # 提交工具均无锁），无自阻塞风险。
    with knowledge_distill_lock(project_root):
        # 病灶快照入锁后采集：「决定改什么的读」与「写」必须同处一个互斥区——
        # 扫描在锁外完成时，并发蒸馏 run 持锁重写页面会使 drop_lines / ADR
        # index 行号相对盘上现文错位，机械修复删错行/改错行。语义初筛与体检
        # 报告同以本快照为准（转写前另有 _page_text_by_rel 现读盘上正文兜底）。
        scan = _scan_pages(project_root)
        scan["adr"] = _scan_adrs(project_root)
        semantic_all = _scan_semantic(scan["pages"])

        # 病灶⑥锚点悬空（add-knowledge-anchor-lint-and-prune 1.5）：锚点检查
        # 独立于 validate_knowledge 硬门（design D2，不阻塞折叠校验），此处只
        # 采集进报告「待人工」档并逐页登记 todo 跟踪行（2.1）——MUST NOT 机械
        # 自删悬空锚点行（修复需语义判断定位新位置，删除丢信息）。fail-open：
        # 函数缺席（旧 core 版本共存窗）或单点异常不掀翻整轮体检。
        anchor_fn = getattr(core, "check_anchor_references", None)
        anchor_findings: list = []
        if callable(anchor_fn):
            try:
                anchor_findings = list(anchor_fn(project_root))
            except Exception as e:  # noqa: BLE001 — 病灶⑥采集失败不阻断体检
                log.warning("knowledge", f"锚点存活检查失败（fail-open）：{e}")
        if anchor_findings:
            counts["pending_manual"] += len(anchor_findings)
            details["anchor_findings"] = anchor_findings

        # 台账提前加载（1.1 解冻点）：escalated 指纹在切片前从候选中剔除——
        # 切片 semantic_all[:MAX_SEMANTIC_RUNS] 已定，循环内 continue 无法让
        # 名额回流到第 11+ 条候选（escalated-skip 占槽会把转写预算锁死在挂起
        # 疑点上，新候选当日零入账）；剔除后 escalated 不再计入转写预算。
        ledger = _load_findings_ledger(project_root)
        escalated = _escalated_entries(ledger)
        escalated_open = bool(escalated)
        escalated_fps = set(escalated)
        # 同指纹候选去重（code-review fa6043ce1992，与 escalated 剔除一趟完成）：
        # _scan_semantic 的 seen_pairs 按「page|原始 rule 文本」拼对去重，同一
        # 规则行在同页出现两次时（A副本1,B）与（A副本2,B）是不同 pair 键、产出
        # 两条候选，但 _finding_fingerprint 输入为（page, 归一化 rule, digits），
        # 两条候选指纹完全相同——不去重则第一条走 fixed 提交后，第二条命中
        # entry.status=="fixed" 重开 suspected 分支再消耗一个名额、再 spawn 一个
        # run 重复复核同一矛盾。同指纹只保留首条（发现顺序不变，豁免路径因哈希
        # 未变不受影响），名额消耗语义对正常单条路径完全不变。
        semantic_pending: list[dict] = []
        seen_candidate_fps: set[str] = set()
        for f in semantic_all:
            fp = _finding_fingerprint(f)
            if fp in escalated_fps or fp in seen_candidate_fps:
                continue
            seen_candidate_fps.add(fp)
            semantic_pending.append(f)

        # 语义初筛候选消费序 = semantic_pending；单轮转写名额（MAX_SEMANTIC_RUNS）
        # 由语义循环按实际派发 run 数消耗（游标/名额见语义循环处注释），此处
        # 不再预切片——原「[:MAX_SEMANTIC_RUNS] 截断 + 循环前留痕」下，exempt
        # （内容未变豁免）条目白占名额（循环内哈希比对后 continue 不 spawn
        # run），豁免条目一多新候选当日零入账，与 escalated 占槽同构。
        semantic_quota = MAX_SEMANTIC_RUNS
        semantic_cursor = 0

        # escalated 报告留痕（1.1/1.2）：移出循环、明细折叠为单条聚合汇总
        # （条数 + 最长龄期，_render_report 专节渲染），不再逐条展开堆积。
        if escalated:
            counts["pending_manual"] += 1
            details["escalated_summary"] = _escalated_summary(escalated)

        # 修复前违规快照：提交闸门只否决「本轮修复新引入的违规」。机械项只修
        # 悬空溯源/格式/ADR index 三类，真相源里脚本修不了的既有违规（marker
        # 缺失等报告项、kebab 名、链接失配、ADR 正文改写……）若一并否决，单个
        # 报告类病灶就会令整轮机械修复被回滚、机械车道被单点病灶长期空转——
        # 修复前后违规清单取差集，既有违规不拦提交，仍走各自报告/待人工路径。
        # 裸调改经 safe_validate 包装（code-review 8074e216699a，复用 backfill
        # 4b72c899e0ef 单实现）：校验器异常不再穿出 run_audit（否则日戳不落
        # 盘，当日每个 300s 检查点重复失败刷屏）。基线异常的段失败分支对齐
        # backfill 自举/史前段口径：本段尚未修复、无产出可回滚，登记待人工后
        # 跳过机械修复，不掀翻整轮体检。
        baseline_ok, baseline_violations = safe_validate(project_root, validate)
        before_violations = set(baseline_violations)
        if not baseline_ok:
            counts["pending_manual"] += 1
            details["manual"].append(
                "机械修复前违规基线采集失败（校验器异常），本轮机械修复未执行，"
                "待下轮体检或人工核查"
            )
        # carryover：机械段开始前 spec/knowledge/ 已有的未提交改动（上一轮提交
        # 失败 fail-open 留盘的已验证产出、人工在盘上的编辑）。回滚纪律与语义
        # 段同款：只还原本轮触达的文件，不得全目录连带清除。用严格变体采集
        # （code-review b4537a2d3256，对齐语义段 909237f50444）：fail-open 空
        # 集会把采集失败伪装成「无 carryover」，回滚差集随即把进锁前已在场的
        # 未提交改动当本轮产出连带清除；基线不可得时在回滚分支跳过差集回滚。
        carryover = knowledge_dirty_files_or_none(project_root)
        if baseline_ok:
            fixed, manual_fixes, rewritten_rels, fix_cats = _apply_mechanical(
                project_root, scan
            )
        else:
            # 基线异常段已登记待人工：零产出自然跳过下方提交闸门与回滚分支。
            # 空产出类型对齐 _apply_mechanical 返回契约（code-review
            # cba5fa1f4da0）：fix_cats 是分类计数 dict、rewritten_rels 是页
            # relpath 集合，按 list 初始化属潜伏类型错位——下游任何在基线失败
            # 分支消费 fix_cats 键或对 rewritten_rels 做集合运算的改动会 TypeError。
            fixed, manual_fixes = [], []
            rewritten_rels, fix_cats = set(), {"dangling": 0, "format": 0, "adr": 0}
        if manual_fixes:
            counts["pending_manual"] += len(manual_fixes)
            details["manual"].extend(manual_fixes)
        if fixed:
            try:
                _, violations = validate_with_repair(
                    project_root,
                    validate,
                    spawn,
                    "",
                    f"ka-fix-{int(time.time())}",
                    repair_rounds=0,  # 机械自修无 run 语境：只验不改（显式声明）
                )
            except Exception as e:  # noqa: BLE001 - 校验器/修正环异常不穿出体检
                # 多参签名与 safe_validate 单参违规清单契约不对接，按语义段既有
                # try/except 形态包装（code-review 8074e216699a）：异常折算为
                # 单条违规串走下方差集闸门——不在基线内即判闸门未过回滚（对齐
                # backfill 剪枝闸门「校验器异常视为闸门未过」口径）。
                violations = [f"校验器异常：{e}"]
            new_violations = [v for v in violations if str(v) not in before_violations]
            if not new_violations:
                summary = (
                    f"悬空溯源 {fix_cats['dangling']} 处"
                    f"/格式 {fix_cats['format']} 页"
                    f"/ADR 索引 {fix_cats['adr']} 项"
                )
                try:
                    # pathspec 收窄为本轮实际改写页（对齐语义段 5e5e4ea03d8c
                    # 纪律）：整目录 pathspec 会把进锁前已在场的 carryover
                    # （前序 fail-open 留盘产出、人工编辑）卷进 audit fix 提交；
                    # carryover 留工作区由收尾 leftover 曝光，与回滚段「只还原
                    # 本轮触达文件」口径对称。
                    commit(
                        project_root,
                        sorted(rewritten_rels),
                        f"[fenix] knowledge: audit fix {summary}",
                    )
                except Exception as e:  # noqa: BLE001 - 提交失败 fail-open（内容已在盘上）
                    log.warning("knowledge", f"audit 机械修复提交失败（fail-open）：{e}")
                # 机械修复已落盘（提交失败 fail-open 时内容同样在盘上）。
                # 只收实际发生盘上改写的页：sources 全悬空保留原值转待人工的页
                # 盘上未变、快照仍代表现状，其疑点照常复核，不得误标「本批已纠偏」。
                remediated_pages |= rewritten_rels
                counts["fixed"] = len(fixed)
                details["fixed"] = fixed
            else:
                # 只回滚本轮机械修复触达的文件；carryover 在场改动不属本轮产出。
                # 本轮若恰好也改写了 carryover 在场文件则无法拆分，该文件保持在
                # 盘（转写段收尾 leftover 告警与 ADR 目录未提交改动报告可见），
                # 交由下一轮体检或人工处置，不连带销毁既有未提交内容。
                dirty_after_fix = knowledge_dirty_files_or_none(project_root)
                if dirty_after_fix is None:
                    # git 状态采集失败（对齐语义段 909237f50444 口径）：fail-open
                    # 空集会把采集失败伪装成「无改动」，discard_paths 退化为
                    # no-op，机械修复产物滞留盘上却宣称已回滚。跳过回滚、如实
                    # 留痕交人工核查。
                    counts["pending_manual"] += 1
                    details["manual"].append(
                        "机械修复引入新违规：git 状态采集失败，本轮机械修复未回滚，"
                        "请人工核查"
                    )
                elif carryover is None:
                    # 回滚基线不可得（code-review b4537a2d3256）：机械段开始前
                    # carryover 采集失败时按空集继续，差集会把进锁前已在场的
                    # 未提交改动（前序 fail-open 留盘产出、人工编辑）当本轮
                    # 产出连带清除。对齐语义段口径跳过差集回滚、转待人工
                    # 留痕，不执行 discard_paths。
                    counts["pending_manual"] += 1
                    details["manual"].append(
                        "机械修复引入新违规：进锁前回滚基线采集失败，本轮机械"
                        "修复未回滚以免连带清除既有未提交改动，请人工核查"
                    )
                else:
                    discard_paths(
                        project_root,
                        sorted(dirty_after_fix - carryover),
                        log=log,
                    )
                    counts["pending_manual"] += 1
                    details["manual"].append(
                        f"机械修复引入新违规，已回滚：{new_violations[:3]}"
                    )

    # ── 语义转写（矛盾/重复 → 定向蒸馏 run；疑点台账接入豁免/去重/升级） ──
    # escalated 条目已在切片前剔除（1.1）：不进本循环、不占转写预算，也不再
    # 需要循环内 skip 分支；其留痕由循环前聚合汇总统一渲染。
    # 转写名额（MAX_SEMANTIC_RUNS＝单轮转写 run 数上限）按实际派发 run 数
    # 消耗：superseded-in-batch / exempt（内容未变豁免）两条 continue 出口
    # 不 spawn run、不占额，名额自动回流给后续候选；豁免判定（两页哈希比对）
    # 仍在循环内进行——切片点在机械段之前，提前剔除会拿到纠偏前的滞后哈希、
    # 还会丢掉涉及页已纠偏时的 superseded-in-batch 分类。名额耗尽即停，剩余
    # 候选由循环后的截断留痕转入待人工明细。
    idx = 0
    while semantic_cursor < len(semantic_pending) and semantic_quota > 0:
        finding = semantic_pending[semantic_cursor]
        semantic_cursor += 1
        idx += 1
        fp = _finding_fingerprint(finding)
        entry = ledger.get(fp)
        if not isinstance(entry, dict):
            # 台账条目人工编辑/旧版本可能写坏为非 dict 值（如字符串）：按缺
            # 席同口径用 _new_finding_entry 重建走正常复核流程，非 dict 且非
            # None 时 WARNING 留痕，不让单条损坏条目炸整轮 audit 车道（与
            # _record_verdict 对 verdicts 的就地补齐、review_rounds 就地归零、
            # _escalated_entries 的 isinstance 过滤同口径）。
            if entry is not None:
                log.warning(
                    "knowledge",
                    f"audit 台账条目类型损坏（{type(entry).__name__}），按缺席重建："
                    f"{finding['kind']}"
                    f"（{finding['a']['page']} × {finding['b']['page']}）",
                )
            entry = _new_finding_entry(finding)
            ledger[fp] = entry
            _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
        pages = [finding["a"]["page"], finding["b"]["page"]]

        # 同批快照滞后去重（2.3）：疑点清单在扫描开始一次性快照，涉及页在本批
        # 已被纠偏（机械段提交或此前转写提交，含 fail-open 落盘）时，快照规则
        # 行已不代表盘上现状，复核是白跑——标记 superseded-in-batch 跳过。
        if pages[0] in remediated_pages or pages[1] in remediated_pages:
            entry["status"] = "superseded-in-batch"
            entry["updated_at"] = _today()
            _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
            counts["superseded"] += 1
            details["superseded"].append(
                f"{finding['kind']}（{pages[0]} × {pages[1]}）：涉及页本批已纠偏，跳过"
            )
            continue

        # no-conflict 按内容豁免（2.1）：两页全文 sha256 均未变才跳派；任一页
        # 变化即解冻回 suspected 照常派发，升级轮次同步清零（豁免解冻重派不计
        # 入升级轮次——每次内容变更重置，翻转情形保有再审价值）。比对不受
        # no_conflict_exempt 开关门控（code-review f327001bc988 降级跳派）：
        # 开关关闭时历史 exempt 条目若落空进复核，既不走哈希豁免也不被重开
        # （重开分支只覆盖 fixed/superseded-in-batch），状态停留 exempt 却每日
        # 照常派发转写 run 消耗名额、判 no-conflict 后 status 又写回 exempt，
        # 形成每日重复复核同一批旧疑点、新候选名额被占持续溢出转待人工的不收敛
        # 循环——统一按页哈希比对跳派/解冻，内容未变即收敛，不再白耗名额。
        if entry.get("status") == "exempt":
            # page_hashes 人工编辑/旧版本可能写坏为非 dict 值（如字符串/JSON
            # null——键在场时 .get 的缺省 {} 不生效）：就地归一为空 dict 按无
            # 豁免键处理自然走解冻重派并 WARNING 留痕，不让 AttributeError 穿
            # 出 run_audit 令整轮体检反复失败（与 _record_verdict 对 verdicts
            # 的就地补齐、review_rounds 就地归零同口径）。
            exempt_hashes = entry.get("page_hashes")
            if not isinstance(exempt_hashes, dict):
                log.warning(
                    "knowledge",
                    f"audit 台账条目 page_hashes 类型损坏"
                    f"（{type(exempt_hashes).__name__}），就地归一解冻重派："
                    f"{finding['kind']}（{pages[0]} × {pages[1]}）",
                )
                exempt_hashes = {}
                entry["page_hashes"] = exempt_hashes
            # 涉事页在扫描快照后被外部删除时 _page_text_by_rel 返回空串：哈希
            # 与豁免键失配，走下方「盘面已变」解冻回 suspected 照常派发；权限
            # 错误（is_file 通过后 read_text 仍可抛 OSError）落 except 分支同样
            # 解冻（转写段 try 按既有单点失败路径隔离）。两条路都不让 OSError
            # 穿出 run_audit 令整轮体检反复失败（对齐 _collect_pages 防护口径）。
            try:
                cur_hashes = {
                    rel: _page_hash(project_root, rel)
                    for rel in dict.fromkeys(pages)
                }
            except OSError:
                cur_hashes = None
            if cur_hashes is not None and all(
                exempt_hashes.get(rel) == h for rel, h in cur_hashes.items()
            ):
                entry["exempted_at"] = _today()
                entry["updated_at"] = entry["exempted_at"]
                _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
                counts["exempt"] += 1
                details["exempt"].append(
                    f"{finding['kind']}（{pages[0]} × {pages[1]}）：两页内容未变，豁免复核"
                )
                continue
            entry["status"] = "suspected"
            entry["review_rounds"] = 0
            entry["updated_at"] = _today()
            _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
        elif entry.get("status") in ("fixed", "superseded-in-batch"):
            # 存量已纠偏/已跳过条目再次被扫出：真相源仍有该疑点，重开复核
            entry["status"] = "suspected"
            entry["updated_at"] = _today()
            _save_findings_ledger(project_root, ledger, own_fingerprints={fp})

        # 进入复核：升级轮次 +1（连续 N 轮无确定性判定即升级，N 见配置）。
        # review_rounds 人工编辑/旧版本可能写坏为非数字：就地归零重计走正常
        # 复核并 WARNING 留痕，不让单条损坏条目炸整轮 audit 车道（与
        # _record_verdict 对 verdicts 的就地补齐同口径）。
        raw_rounds = entry.get("review_rounds")
        try:
            prev_rounds = int(raw_rounds or 0)
        except (TypeError, ValueError):
            prev_rounds = 0
            log.warning(
                "knowledge",
                f"audit 台账条目 review_rounds 类型损坏（{raw_rounds!r}），"
                f"就地归零重计：{finding['kind']}"
                f"（{pages[0]} × {pages[1]}）",
            )
        entry["review_rounds"] = prev_rounds + 1

        # 写段取蒸馏锁（同机械段）：每次转写迭代的 spawn→validate→提交/回滚
        # 整体与 DistillManager / run_backfill 串行（与 run_backfill 批次同款
        # 粒度），转写产出在提交前不再可能被并发蒸馏 run 的 discard 清掉。
        with knowledge_distill_lock(project_root):
            run_id = f"ka-rewrite{idx}-{int(time.time())}"
            # 提交/回滚纪律以 spec/knowledge/ 的 git dirty 状态为唯一依据；
            # carryover 是本轮开始前已存在的未提交改动（如机械段提交失败遗留的
            # 已验证产出），失败回滚只作用于本轮新触达的文件。
            carryover = knowledge_dirty_files_or_none(project_root)
            if carryover is None:
                # git 状态采集失败（code-review 909237f50444）：回滚基线不可得，
                # 若按空集继续，失败回滚会把进锁前已存在的未提交改动当本 run
                # 产出连带清除。跳过本轮转写，条目保持 suspected 等下轮复核
                # （升级轮次照常入账，连续无确定性判定照常升级）。
                counts["pending_manual"] += 1
                details["manual"].append(
                    f"{finding['kind']}（{pages[0]} × {pages[1]}）：git 状态采集失败，"
                    "本轮转写跳过，保持 suspected 待下轮复核"
                )
                _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
                continue
            # 违规基线进锁后、spawn 前采集（与机械段 before_violations 同款口径）：
            # 新发违规只在「相对本基线」判定，真相源里与 carryover 无关的既有
            # 违规（marker 缺失等报告类病灶）不拦、不触发转写失败分支的待人工
            # 曝光。
            # safe_validate 包装（code-review 8074e216699a）：校验器异常不穿出
            # run_audit；本出口未及 spawn 不耗转写名额，按上方 carryover 采集
            # 失败同款分支保持 suspected 待下轮复核。
            baseline_ok, baseline_violations = safe_validate(project_root, validate)
            if not baseline_ok:
                counts["pending_manual"] += 1
                details["manual"].append(
                    f"{finding['kind']}（{pages[0]} × {pages[1]}）：违规基线采集失败"
                    f"（{baseline_violations[0]}），本轮转写跳过，保持 suspected "
                    "待下轮复核"
                )
                _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
                continue
            before_violations = set(baseline_violations)
            try:
                # prompt 构建纳入同一 try（code-review 52c1a762cce9）：audit.md
                # 缺失/混入非 UTF-8 字节、涉事页在 is_file 检查后被删除或权限
                # 变化（read_text 抛 OSError）都会在此抛异常——位于 try 块之外
                # 会穿出循环与 run_audit，整轮体检中止、日戳不落盘，当日每个
                # 检查点重跑重报；纳入后按既有转写失败路径单点隔离。
                prompt = build_audit_prompt(
                    finding["kind"],
                    _context_block("页面甲", {
                        "page": finding["a"]["page"],
                        "rule": finding["a"]["rule"],
                        "text": _page_text_by_rel(
                            project_root, finding["a"]["page"], log=log
                        ),
                    }),
                    _context_block("页面乙", {
                        "page": finding["b"]["page"],
                        "rule": finding["b"]["rule"],
                        "text": _page_text_by_rel(
                            project_root, finding["b"]["page"], log=log
                        ),
                    }),
                    logger=log,
                    project_root=project_root,
                )
                spawn(prompt, run_id)
                # run 已 spawn 才消耗转写名额（code-review 781342f664eb）：扣减
                # 从循环头部下移到此处，carryover 采集失败 / prompt 构建异常等
                # 未及 spawn 的出口不白耗名额；失败 run 同样计额。
                semantic_quota -= 1
                # 透传进锁后采集的违规基线（与 backfill 批次同款差集口径）：修正
                # 反馈与最终否决只看本轮新引入的违规——真相源既有的报告类病灶
                # （超 150 行硬顶页、marker 缺失等）不令转写 run 恒判失败空转、
                # 误回滚有效重写并推高 review_rounds 误升级。
                ok, violations = validate_with_repair(
                    project_root,
                    validate,
                    spawn,
                    prompt,
                    run_id,
                    before_violations=before_violations,
                )
            except Exception as e:  # noqa: BLE001 - 单个转写失败不阻塞其余
                ok, violations = False, [f"转写 run 失败：{e}"]
            dirty_now = knowledge_dirty_files_or_none(project_root)
            if dirty_now is None:
                # git 状态采集失败（code-review 909237f50444）：无法区分「确无
                # 改动」与「采集失败」——按空集继续会把 run 实际已改写误判为
                # 判无矛盾，并以改写后页面现文固化 page_hashes 豁免键，盘上矛盾
                # 规则行从此逃脱复核。跳过判定入账（不写 page_hashes），条目保持
                # suspected 等下轮复核；本 run 已验证产出留工作区，由收尾
                # leftover 曝光。
                counts["pending_manual"] += 1
                details["manual"].append(
                    f"{finding['kind']}（{pages[0]} × {pages[1]}）：git 状态采集失败，"
                    "无法判定改写结果，保持 suspected 待下轮复核"
                )
                _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
                continue
            # 本 run 新触达的文件（2.3 快照滞后去重的「已纠偏」判定基准）：carryover
            # 是本轮开始前已存在的未提交改动，不是本 run 的产出，既不能当作该疑点的
            # 「重写」证据，也不能据此把涉及页标记为本批已纠偏。
            touched = dirty_now - carryover
            if not ok:
                # 只回滚本轮触达的文件，不连带 carryover；本轮若改到 carryover
                # 在场文件则无法拆分——对齐机械段回滚口径：无法拆分的文件保持
                # 在盘不回滚（与 carryover 无关的既有违规不拦，carryover 里的
                # 机械产出下一轮体检可重建，人工在盘上的编辑不可重建，不得因
                # 新发违规被连带销毁）。
                discard_paths(project_root, sorted(touched), log=log)
                # safe_validate 包装（code-review 81f21813b6af，对齐 1687/1940
                # 行基线采集口径）：畸形页面内容令校验器在此抛异常时不再穿出
                # 语义循环与 run_audit（循环的 try 只包 spawn/validate_with_repair，
                # 不含此段），否则整轮体检中止、last_audit_date 不落盘，此后每个
                # 300s 检查点重复失败刷屏。异常折算为单条「校验器异常：…」违规
                # 串，不在 before_violations 内即走下方既有回滚/待人工分支。
                _, post_violations = safe_validate(project_root, validate)
                new_violations = set(post_violations) - before_violations
                if dirty_now & carryover and new_violations:
                    # 本轮改动卷入的 carryover 在场文件无法拆分回滚：保持在盘
                    # 不 restore——discard_paths 只做 restore+clean、无侧档备份
                    # （core.knowledge._backup_knowledge_tracked 式先例未接入），
                    # restore 会把进锁前已在场的人工未提交编辑整体还原到 HEAD
                    # 永久销毁；清掉本轮 touched 后仍在场的新违规由收尾 leftover
                    # 告警与本条待人工明细曝光，交下一轮体检或人工处置。
                    details["manual"].append(
                        f"{finding['kind']} 转写失败且本轮改动与进锁前未提交改动"
                        f"（carryover）无法拆分，涉 carryover 文件保持在盘不回滚"
                        f"（人工编辑不可重建，不因新发违规连带销毁），请人工核查："
                        f"{sorted(dirty_now & carryover)[:5]}"
                    )
                counts["pending_manual"] += 1
                if entry["review_rounds"] >= cfg["escalate_after_rounds"]:
                    # 连续两轮进入复核均未产出确定性判定（仍 suspected，如转写
                    # 失败回滚）→ 升级待人工：停止自动复核。todo.md 登记收敛
                    # 为循环后单条聚合行（1.3），此处只留本 run 升级事件明细。
                    entry["status"] = "escalated"
                    entry["updated_at"] = _today()
                    _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
                    details["manual"].append(
                        f"{finding['kind']}（{pages[0]} × {pages[1]}）：连续 "
                        f"{entry['review_rounds']} 轮复核无确定性判定，升级待人工（escalated）"
                    )
                    continue
                details["manual"].append(
                    f"{finding['kind']} 转写失败（{finding['a']['page']} × {finding['b']['page']}）："
                    f"{violations[:2]}，已登记 todo.md"
                )
                # todo 留痕 fail-open（对齐 run_backfill 失败分支
                # _append_todo_fail_open 口径）：append_todo_line 持锁/读盘/回写
                # 阶段的 OSError（.fenix 只读、磁盘满等）会向外抛，穿出 run_audit
                # 令日戳不落盘、此后每个 300s 检查点整轮重跑并重复消耗转写配额；
                # todo 按契约是给人看的队列，留痕失败降级 WARNING 不阻断体检。
                try:
                    append_todo_line(
                        project_root,
                        f"audit 语义项转写失败：{finding['kind']}"
                        f"（{finding['a']['page']} × {finding['b']['page']}），请人工核查",
                    )
                except OSError as e:
                    log.warning("knowledge", f"audit todo 待办追加失败（fail-open）：{e}")
                _save_findings_ledger(project_root, ledger, own_fingerprints={fp})  # 升级轮次入账
                continue
            if not touched:
                # 「判无矛盾」零改动收场：以本 run 新触达为准——转写 run 把修正落
                # 到涉事两页之外的第三页同样计入 touched 并被下方提交收编，不会滞留
                # 工作区被误判为零改动；carryover 在场改动不是本 run 的判定产出，
                # 不收编进本笔提交（留待其余疑点的 run 或收尾 leftover 曝光）。
                counts["passed"] += 1
                details["no_conflict"].append(
                    f"{finding['kind']}（{finding['a']['page']} × {finding['b']['page']}）：判无矛盾"
                )
                # 判定入账（2.2）：记两页全文哈希作下次初筛的内容豁免键。涉事页
                # 被外部删除时 _page_text_by_rel 返回空串（不抛错），会以 sha256("")
                # 固化豁免键——页缺席期语义上等价于疑点失效，页日后重建即哈希失配
                # 解冻重派，不会错误豁免；权限错误（read_text 抛 OSError）才走下方
                # 降级：仅入账判定、不记豁免键，不让 OSError 穿出 run_audit 令整轮
                # 体检反复失败（对齐 _collect_pages 防护口径）。
                try:
                    verdict_hashes = {
                        rel: _page_hash(project_root, rel)
                        for rel in dict.fromkeys(pages)
                    }
                except OSError:
                    verdict_hashes = None
                _record_verdict(entry, "no-conflict", page_hashes=verdict_hashes)
                _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
                continue
            summary = f"{finding['kind']} {finding['a']['page']} × {finding['b']['page']}"
            commit_msg = f"[fenix] knowledge: audit rewrite {summary}"
            # pathspec 收窄为本 run 实际触达的文件（code-review 5e5e4ea03d8c）：
            # touched ⊆ spec/knowledge/（knowledge_dirty_files 只扫该目录），整目录
            # pathspec 会把进锁前已在场的 carryover（前序 fail-open 留盘产出、人工
            # 未提交编辑）一并扫进「audit rewrite」提交，与上方「不收编进本笔提交」
            # 的注释承诺矛盾；carryover 留工作区由收尾 leftover 曝光、后续 pathspec
            # 提交自然扫入（与 backfill 车道同口径）。
            try:
                commit(project_root, sorted(touched), commit_msg)
            except Exception as e:  # noqa: BLE001
                log.warning("knowledge", f"audit 转写提交失败（fail-open）：{e}")
            counts["rewritten"] += 1
            details["rewritten"].append(summary)
            # 判定入账（2.2）：重写提交记 fixed；本 run 触达的页快照规则行已滞后，
            # 后续涉及同页的疑点走快照滞后去重（按实际触达而非疑点对全页标记——
            # 未被改动的另一页快照仍有效，其疑点照常复核）
            _record_verdict(entry, "fixed", commit=commit_msg)
            _save_findings_ledger(project_root, ledger, own_fingerprints={fp})
            remediated_pages |= touched

    # 语义初筛截断显式留痕（名额耗尽出口）：未被本轮消费的候选不静默丢弃，
    # 转入待人工明细（报告呈现为「共 N 条、转写名额已用尽、其余人工核查」），
    # 体检报告不再对被截断的矛盾/重复候选呈现为「无更多语义发现」。
    semantic_overflow = semantic_pending[semantic_cursor:]
    if semantic_overflow:
        counts["pending_manual"] += 1
        details["manual"].append(
            f"语义初筛候选共 {len(semantic_pending)} 条，本轮转写名额 "
            f"{MAX_SEMANTIC_RUNS} 个已用尽（豁免/已纠偏疑点不占额），"
            f"其余 {len(semantic_overflow)} 条请人工核查"
        )

    # escalated 视图收尾渲染前从盘上台账重读（对齐语义循环回写的己方指纹键
    # 口径）：循环内每次回写只落本方指纹键，盘上台账已是此刻权威视图——开局
    # 快照里的 escalated 条目可能在循环期间（最多 MAX_SEMANTIC_RUNS 个转写
    # run）被 consume_arbitration 消费删除（dashboard --serve / 300s 检查点），
    # 若仍以开局快照渲染 todo 聚合行、disputed 注记与报告汇总，已消费条目会
    # 以待仲裁形态复活，人工仲裁决定被静默作废。本轮循环内新升级的条目升级
    # 时已按己方键落盘，重读自然计入。
    escalated = _escalated_entries(_load_findings_ledger(project_root))

    # 升级登记聚合行（1.3）：循环后写一次，同前缀替换不追加（龄期逐日推进由
    # upsert 整行替换消化，聚合行不变成每日重述）；历史逐条行（旧前缀）一并
    # 清理；台账 escalated 清零（仲裁消费/人工删条目）时按纯清理语义摘除残留。
    # upsert 同 append 口径 fail-open：写路径 OSError（.fenix 只读/磁盘满等）
    # 降级 WARNING，不掀翻收尾（报告/日戳/last_scale 照常落盘）。
    #
    # 节拍门控（evo-knowledge-audit-reminder-frequency-decay 1.2）：超龄且持续
    # 零消费的聚合提醒降频为每 stale_days 天一拍。不应拍时**完全不调用
    # upsert**（不写盘不提交，聚合行保持上次原文不清空）——MUST NOT 以
    # 「_escalated_todo_line 返回空串」实现跳过：upsert 对空串走纯清理语义
    # （knowledge_backfill），会删除聚合行、丢失欠账信号。门控只包住 todo
    # 聚合行拍出：disputed 注记（下方既有段）与体检报告汇总
    # （_escalated_summary，:2019/:2642）不经过本判定，欠账信号不丢失。
    today = _today()
    beat_state = _read_state(project_root)
    due, decayed = _escalated_reminder_due(
        escalated,
        beat_state,
        today,
        stale_days=cfg["escalated_stale_days"],
    )
    if not due:
        prev_dt = parse_ts(
            _state_date(beat_state, STATE_KEY_ESCALATED_REMINDED) or ""
        )
        next_date = (
            (prev_dt + timedelta(days=cfg["escalated_stale_days"])).date().isoformat()
            if prev_dt
            else "?"
        )
        log.info(
            "knowledge",
            f"escalated todo 聚合提醒降频跳过本拍（{len(escalated)} 条欠账仍在，"
            f"disputed 注记与仲裁消费检查点不受影响；下次提醒日 {next_date}）",
        )
    else:
        try:
            wrote = upsert_todo_line(
                project_root,
                TODO_ESCALATED_AGG_PREFIX,
                _escalated_todo_line(escalated, decayed=decayed),
                cleanup_prefixes=(TODO_ESCALATED_LEGACY_PREFIX,),
            )
        except OSError as e:
            log.warning(
                "knowledge", f"escalated todo 聚合行 upsert 失败（fail-open）：{e}"
            )
            wrote = False
        if escalated and wrote:
            # 节拍状态刷新：仅 upsert 实际写盘（True）时持 _state_write_lock
            # 回读合并刷新（同 last_audit_date 合并口径，只改本 SPEC 三键，
            # 不覆盖他人快照）；upsert 返回 False（幂等零写/strict 解码跳过）
            # 或抛 OSError（上方 fail-open）时不刷新日期，下一轮体检重试——
            # 避免写失败反被降频抑制 stale_days 天。
            with _state_write_lock(project_root):
                state = _read_state(project_root)
                # 收缩判定先于指纹集覆写：把 fp_set 改成本轮集合后再判「真子集」
                # 恒为 False，集合减少的消费记账会永不触发（单测抓出）。
                shrink = _escalated_set_shrank(
                    escalated, _escalated_prev_fingerprints(state)
                )
                state[STATE_KEY_ESCALATED_REMINDED] = today
                state[STATE_KEY_ESCALATED_FP_SET] = sorted(escalated)
                if shrink:
                    # 集合减少视同消费活动（1.1 规则 6）：恢复每日节拍。
                    state[STATE_KEY_ESCALATED_CONSUMED] = today
                _write_state(project_root, state)
        elif not escalated:
            # escalated 空集旁路降频：照常 upsert 走纯清理（摘除残留行），
            # 随后复位三键（键本就不在场时零写，保持轻量）。空集无提醒可
            # 抑制，即使 upsert 零写/失败也照常复位——空集恒应拍自愈。
            with _state_write_lock(project_root):
                state = _read_state(project_root)
                stale_keys = [
                    k
                    for k in (
                        STATE_KEY_ESCALATED_REMINDED,
                        STATE_KEY_ESCALATED_FP_SET,
                        STATE_KEY_ESCALATED_CONSUMED,
                    )
                    if k in state
                ]
                if stale_keys:
                    for k in stale_keys:
                        del state[k]
                    _write_state(project_root, state)

    # 超龄注记（2.1）：escalated 超过阈值天数 → 涉事页顶 disputed 注记（机器
    # 可读 HTML 注释、不含 knowledge: 前缀、不引用 archive 路径、写前查 150
    # 行硬顶）。写盘与提交同取蒸馏锁（同机械段/转写段/仲裁消费段口径），写完
    # 走既有 [fenix] knowledge 提交路径自提交——框架自己的注记改动不留工作区，
    # 避免成为下一轮 audit 的 dirty carryover 告警源。
    stale_days = cfg["escalated_stale_days"]
    desired = _disputed_targets(escalated, stale_days, logger=log)
    annotated = {p["rel"] for p in scan["pages"] if _DISPUTED_RE.search(p["text"])}
    with knowledge_distill_lock(project_root):
        changed, note_skipped = _sync_disputed_annotations(
            project_root,
            desired,
            restrict_pages=set(desired) | annotated,
            logger=log,
        )
        # 提交留在临界区内：锁外提交的窗口期里，并发蒸馏 run 会把刚落盘未提交
        # 的注记当 carryover，其全目录 pathspec 提交还会把注记卷进蒸馏提交
        # （污染提交归属），或与注记提交撞 git index.lock 走 fail-open 告警。
        if changed:
            try:
                # pathspec 收窄为本轮实际改写页（对齐语义段 5e5e4ea03d8c 纪律）：
                # 整目录 pathspec 会把进锁前已在场的 carryover 卷进注记提交，
                # 污染提交归属；carryover 留工作区由收尾 leftover 曝光。
                commit(
                    project_root,
                    sorted(changed),
                    f"[fenix] knowledge: audit disputed 注记同步（{len(changed)} 页）",
                )
            except Exception as e:  # noqa: BLE001 - 提交失败 fail-open（内容已在盘上）
                log.warning("knowledge", f"disputed 注记提交失败（fail-open）：{e}")
    if note_skipped:
        counts["pending_manual"] += 1
        details["manual"].append(
            f"disputed 注记写入跳过（页超 {LINE_CAP} 行硬顶）：{'、'.join(note_skipped)}"
        )

    leftover = knowledge_dirty_files(project_root)
    if leftover:
        # 转写段结束仍有未提交改动（提交失败 fail-open 的已验证产出）显式
        # 曝光，留待后续提交扫入或人工处置，不再无声滞留工作区。
        log.warning(
            "knowledge",
            f"audit 转写段结束仍有未提交改动（多为已验证产出，留待后续提交或人工处置）："
            f"{sorted(leftover)[:5]}",
        )

    # ── 报告项与规模趋势 ──
    manual_items = (
        [f"{item['rel']}：超 {LINE_CAP} 行硬顶（{item['lines']} 行）" for item in scan["overcap"]]
        + list(scan["dangling_suspect"])
        + [f"{rel}：能力页 marker 缺失或不可解析" for rel in scan["no_marker"]]
        + list(scan["unreadable"])
        + [f"ADR supersede 链断裂：{item}" for item in scan["adr"]["broken_chain"]]
        + list(scan["adr"]["unreadable"])
        + (
            [f"ADR 目录存在未提交改动：{len(scan['adr']['adr_dirty'])} 项"]
            if scan["adr"]["adr_dirty"]
            else []
        )
    )
    counts["pending_manual"] += len(manual_items)
    details["manual"] = details["manual"] + manual_items

    # 待人工发现逐页登记（evo-knowledge-audit-pending-consumption 2.1）：病灶⑥
    # 锚点发现 + 行数硬顶两类逐页一行 upsert 进 .fenix/todo.md——发现不止步于
    # 报告渲染（发现即终点），登记后驻留可见、页内修复（下轮不再报）自动摘行。
    # 与 escalated 聚合行同为 fail-open：登记失败降级 WARNING 不掀翻收尾。
    _sync_pending_page_todo_lines(
        project_root,
        _pending_page_registrations(
            details.get("anchor_findings") or [], scan["overcap"]
        ),
        log,
    )

    # 干净类别计入「过」
    clean_classes = sum(
        1
        for v in (
            scan["dangling"],
            scan["dangling_suspect"],
            scan["overcap"],
            scan["format"],
            scan["no_marker"],
            scan["unreadable"],
            scan["adr"]["broken_chain"],
            scan["adr"]["unreadable"],
            semantic_pending,
        )
        if not v
    )
    counts["passed"] += clean_classes

    scale = scale_stats(project_root)
    state = _read_state(project_root)
    last_scale = state.get("last_scale")
    # 状态文件损坏值容错（与 _read_state 的 fail-open、台账 review_rounds 的
    # 就地归零同口径）：last_scale 非 dict 形态回空、lines 非数值回 0，WARNING
    # 留痕后按无基线处理——不让 last_scale.get 抛 AttributeError、prev_lines > 0
    # 比较抛 TypeError 令体检车道自此每日失败重试；收尾回写会以本轮 scale 覆盖
    # 损坏值自愈。
    if not isinstance(last_scale, dict):
        if last_scale is not None:
            log.warning(
                "knowledge",
                f"audit 状态文件 last_scale 形状损坏"
                f"（{type(last_scale).__name__}），按无基线处理",
            )
        last_scale = {}
    raw_lines = last_scale.get("lines") or 0
    try:
        prev_lines = int(raw_lines)
    except (TypeError, ValueError):
        if raw_lines:
            log.warning(
                "knowledge",
                f"audit 状态文件 last_scale.lines 值损坏（{raw_lines!r}），按无基线处理",
            )
        prev_lines = 0
    growth = (
        (scale["lines"] - prev_lines) / prev_lines if prev_lines > 0 else 0.0
    )
    slim = growth > GROWTH_FLAG_RATIO
    # 候选清单统一来源：≥ LINE_CAP//2 行的页按行数降序取前列 10（供下一轮
    # 蒸馏/audit 处置），slim 与否只影响「需精简」结论。此前 slim 分支仅取
    # 超 150 行硬顶页——总行数增长达标但无超限页时清单为空、人工无从下手，
    # 且与 not slim 分支（≥半硬顶取前列）口径不一致。
    page_lines = []
    for page in scan["pages"]:
        n = len(page["text"].splitlines())
        if n >= LINE_CAP // 2:
            page_lines.append({"rel": page["rel"], "lines": n})
    slim_candidates = sorted(page_lines, key=lambda x: -x["lines"])[:10]

    # escalated 汇总渲染前重算（code-review 373cc9019334 / 1e00c2c85434）：
    # details["escalated_summary"] 在语义循环前由当时台账快照定格，循环内新升级
    # 的条目（已随收尾前的盘上重读计入 escalated）此前只进 todo 聚合行与
    # disputed 注记——报告汇总少计本轮新升级条目，报告/todo/注记三个出口口径
    # 不一致。用最终 escalated 重算覆盖（escalated 为空时 _escalated_summary
    # 返回 None，汇总节照旧不出）。
    details["escalated_summary"] = _escalated_summary(escalated)
    if escalated_open and not escalated:
        # 开局 escalated 非空时 pending_manual 已 +1；收尾按盘上重读的最终
        # escalated 重算汇总后若已清空（循环期间被外部消费者消费/删除），回撤
        # 该笔幻影计数，与汇总节「共 0 条待人工仲裁」口径对齐（code-review
        # 2d4029f87294）。
        counts["pending_manual"] -= 1

    report = _render_report(
        counts,
        details,
        scale,
        prev_lines,
        growth,
        slim,
        slim_candidates,
        escalated_summary=details.get("escalated_summary"),
        core=core,
    )
    atomic_write_text(project_root / REPORT_RELPATH, report)
    # 收尾回写持 _state_write_lock 重读盘上状态再只写 last_scale：体检期读下
    # 的开局快照到收尾之间，另一进程的消费段/日戳回写可能已落盘其他键，直接
    # 回写陈旧快照会整体覆盖（仲裁留痕丢失、当日日戳丢失致体检重复跑）。
    with _state_write_lock(project_root):
        state = _read_state(project_root)
        state["last_scale"] = scale
        _write_state(project_root, state)

    # ── 编年账 lint 行 + 候选区积压提醒（add-knowledge-inbox-pipeline 4.2/6.1）──
    # audit 轮收尾由 daemon 代码侧追加 lint 行（MUST NOT 依赖车道 LLM 在轮内
    # 直接写 log.md）；积压提醒（≥10 条或最老条目滞留 ≥7 天）随周期轮落一行，
    # 本函数单次调用至多一次（同轮幂等去重）。提醒面 ONLY log.md + dashboard
    # 知识页签计数：MUST NOT 写 AdminStore 人工告警（人工告警降噪偏好，
    # 2026-11-03 裁决）。全段 fail-open，编年账/提醒缺失不改变体检结论。
    append_log = getattr(core, "append_knowledge_log", None)
    commit_log = getattr(core, "commit_log_line", None)
    backlog_hit = getattr(core, "inbox_backlog_hit", None)
    if callable(append_log) and callable(commit_log):
        try:
            if append_log(
                project_root,
                "lint",
                f"audit 体检（修 {counts['fixed']} / 转写 {counts['rewritten']} / "
                f"待人工 {counts['pending_manual']} / 过 {counts['passed']}）",
            ):
                commit_log(project_root, "audit 体检留痕")
        except Exception as e:  # noqa: BLE001 — 编年账失败不改变体检结论
            log.warning("knowledge", f"audit 编年账 lint 行追加失败（fail-open）：{e}")
        if callable(backlog_hit):
            try:
                info = backlog_hit(project_root)
                if info:
                    if append_log(
                        project_root,
                        "lint",
                        f"_inbox 积压提醒：{info['count']} 条滞留"
                        f"（最老 {info['oldest_stay_days']} 天），等待 distill 轮折叠",
                    ):
                        commit_log(project_root, "_inbox 积压提醒")
            except Exception as e:  # noqa: BLE001 — 提醒失败不改变体检结论
                log.warning("knowledge", f"_inbox 积压提醒落账失败（fail-open）：{e}")

    log.info(
        "knowledge",
        f"audit 体检完成：修 {counts['fixed']} / 转写 {counts['rewritten']} / "
        f"豁免 {counts.get('exempt', 0)} / 待人工 {counts['pending_manual']} / "
        f"过 {counts['passed']}"
        + ("（需精简）" if slim else ""),
    )
    return {
        "triggered": True,
        "ok": True,
        "counts": counts,
        "slim_flag": slim,
        "growth": round(growth, 4),
        "scale": scale,
    }


def _render_report(
    counts: dict,
    details: dict,
    scale: dict,
    prev_lines: int,
    growth: float,
    slim: bool,
    slim_candidates: list,
    escalated_summary: Optional[dict] = None,
    core=None,
) -> str:
    # 盖戳口径与编年账/盖戳行对齐（core.knowledge.local_now_stamp，形如
    # 「YYYY-MM-DD HH:MM UTC+8」显式标注本地时区，跨时区排障比对同一锚点）；
    # core.knowledge 缺席时降级裸本地时间（run_audit 传入既有 core 引用，
    # 不再渲染期重复装载；独立调用方缺省 None 时回退 load_knowledge_core
    # 守卫，本文件不能模块级硬导入 core.knowledge）。
    _core_mod = core if core is not None else load_knowledge_core()
    _stamp_fn = getattr(_core_mod, "local_now_stamp", None) if _core_mod else None
    if callable(_stamp_fn):
        _stamp, _tz = _stamp_fn()
        stamp_text = f"{_stamp} {_tz}"
    else:
        stamp_text = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        "# 知识真相源 audit 体检报告",
        "",
        f"- 体检时间：{stamp_text}",
        "- 结论：**需精简**" if slim else "- 结论：通过",
        f"- 计数：过 {counts['passed']} / 修 {counts['fixed']} / "
        f"转写 {counts['rewritten']} / 豁免 {counts.get('exempt', 0)} / "
        f"待人工 {counts['pending_manual']}",
        f"- 规模：{scale.get('domains', 0)} 域 / {scale.get('pages', 0)} 能力页 / "
        f"{scale.get('adrs', 0)} ADR / {scale.get('lines', 0)} 行"
        + (
            f"（上次 {prev_lines} 行，变化 {growth:+.0%}）" if prev_lines else ""
        ),
        "",
    ]
    if slim:
        lines.append("## 需精简：规模增长超 +10%")
        lines.append("")
        lines.append("候选页清单（按行数降序，供下一轮蒸馏/audit 处置）：")
        lines.append("")
        for cand in slim_candidates:
            lines.append(f"- `{cand['rel']}`（{cand['lines']} 行）")
        lines.append("")
    # escalated 明细折叠为单条聚合汇总（1.2）：条数 + 最长龄期，不逐条展开
    if escalated_summary:
        lines.append("## 升级待人工（escalated）汇总")
        lines.append("")
        lines.append(
            f"- 共 {escalated_summary['count']} 条待人工仲裁，最长龄期 "
            f"{escalated_summary['max_age_days']} 天（自 first_seen 起算）"
        )
        lines.append(
            f"- 仲裁入口：`{ARBITRATION_RELPATH}`"
            f"（登记 fingerprint/decision/decided_at/note，框架检查点自动消费）"
        )
        lines.append("")
    # 病灶⑥独立节（add-knowledge-anchor-lint-and-prune 1.5）：悬空/行号违例
    # 逐条列明页与路径，处置档位「待人工」（evo-knowledge-audit-pending-
    # consumption 2.2：「定向转写」无实现通路，措辞收敛），计数已并入待人工
    # 总计数，发现已逐页登记 todo 跟踪行（2.1）
    if details.get("anchor_findings"):
        lines.append("## 病灶⑥：锚点悬空/行号违例（待人工）")
        lines.append("")
        lines.extend(f"- {item}" for item in details["anchor_findings"])
        lines.append("")
    for title, key in (
        ("机械自修明细", "fixed"),
        ("转写明细", "rewritten"),
        ("判无矛盾（初筛误报）", "no_conflict"),
        ("内容未变豁免（台账命中）", "exempt"),
        ("本批跳过（快照滞后重复）", "superseded"),
        ("待人工明细", "manual"),
    ):
        if details.get(key):
            lines.append(f"## {title}")
            lines.append("")
            lines.extend(f"- {item}" for item in details[key])
            lines.append("")
    return "\n".join(lines)


# ── Graphify 关系图生成（D3）——已随功能取消整段下线（2026-09-29）─────────
