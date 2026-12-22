"""core/admin_auto_exec.py — 裁决告警推荐项分级自动执行策略引擎
（add-adjudication-auto-exec 2.1/2.2/2.3）。

pending 升级告警在「推荐明确（arbiter 完整调查产出唯一正向推荐，或单选
项裁决空间唯一选项即推荐）+ 推荐为可逆自限动作
（risk_tier=reversible-experiment）+ 同 SPEC 无共存更高档 pending + 本 SPEC
连续自动执行未超上限」四判据全过时，grace 否决窗（缺省 30 分钟，自推荐
可用时刻起算）满仍 pending 则自动执行推荐 choice——压缩「机器已有答案、
等人点击」的决策就绪后空转段（redesign-chain-panel-ui 事故：arbiter 推荐
到人工点击空转 10h14m、点击内容=机器推荐原文，全链 10h36m；evo-add-
adjudication-choice-coverage-and-stale-nudge 事故：单选项件因无 arbiter 文
本指认永久滞留人工，且 requires_payload 选项自动通道无载荷作者一律跳过）。

设计约束（design.md 决策）：

- 链序不变：本引擎只改变链终点（人工出口）在「有明确推荐 + 可逆动作」时
  的等待语义；human-only 档（state-advance/terminal）继续等人，grace 窗内
  人工否决/改选先到先得。
- 执行复用既有单机器 ``execute_choice_for_disposition``（人工 alert-resolve、
  admin_monitor 直接路径、链 closed 出口、本引擎四处同源，禁复制第四份
  分支逻辑，design 决策 3）。
- grace 窗状态不落盘：到期时刻 = 推荐可用时刻 + grace，读时计算（design
  决策 4）。推荐可用时刻取告警 ``arbiter_upgrade.upgraded_at``（arbiter
  调查完成、推荐落账时刻；告警创建与推荐落账异步，锚 created 会使异步
  升级件否决窗归零），无 upgrade 痕回退 ``created``。
- 连续计数从处置留痕按 actor 派生，不新增状态文件（design 决策 5）。
- fail-open：任何异常单条捕获记日志本轮跳过；enabled=false 整体停用回退
  纯人工语义（design 决策 7）；引擎永不阻塞其他车道。

推荐解析机械约定（判据①后半）：对告警 ``choices[]`` 注册 id 在
``arbiter_upgrade.recommended_action`` 文本做正向提及匹配——否定语境
（「不推荐/不选/勿选/不作为」等就近修饰）不计正向，否定词与提及之间
允许隔同级选项列表（「不推荐 force_advance/abandon」对 abandon 同样
构成否定修饰，redesign 件实证形态）；唯一正向命中方视为「推荐明确」，
零命中或多义命中一律判推荐不明确、跳过等人工（宁跳过勿误执行）。
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from core.admin_store import AGING_ACTOR, DISPOSITION
from core.config import ConfigLoader
from core.timelib import parse_ts

# 引擎日志通道（与 admin_monitor/event_bus 等通道命名同族）
LOG_CHANNEL = "admin_auto_exec"

# 自动执行处置留痕 actor（任务书 2.2：留痕与人工同构，仅 actor 不同）
AUTO_POLICY_ACTOR = "auto-policy"
# 老化升级活动记录 actor（2.3：只做可见性不执行动作；独立 actor 使连续
# auto-exec 计数走查中性跳过，不误计也不误重置）。evo-alert-disposition-
# closure-linkage 1.1：单源收编至上方 from core.admin_store import AGING_ACTOR
# （mark_handled 的 disposition-aging 放宽面与 aging 痕迹闭合共用同一判别
# 常量，防字面量漂移）；本模块命名空间仍导出同名符号（tests 与引擎内引用
# 面 `from core.admin_auto_exec import AGING_ACTOR` 兼容不变）。

# severity 排序（判据③「共存更高严重度」；与 admin_alerts._summary_from_
# unhandled 同一张表语义，此处独立字面量避免读层反向依赖）
_SEVERITY_RANK = {"critical": 3, "major": 2, "minor": 1}

# 执行器连续 skipped 视同「自动执行不可达成」的轮数阈值（item
# bc6ee272d49d：执行器 skipped=True 出口零留痕、连续计数 streak 恒 0、cap
# 永不熔断，被永久拦截的可逆档告警无老化升级可见性——按 alert_id 记连续
# skipped 轮数，达阈值放行 _maybe_aging_escalate 的可逆档老化记录）
_EXECUTOR_SKIPPED_ROUNDS = 3

# STATE 状态表按轮缓存的「未装配」哨兵（evo-alert-disposition-closure-
# linkage 2.2：终态预检的快照生命周期 = 单个扫描轮，scan_once 轮首复位；
# None = 读失败缓存、本轮按「无法确认」处理不重试重读）
_SPECS_CACHE_UNSET = object()

# ── 推荐文本正向提及匹配 ────────────────────────────────────────────
# 否定语境词表（specs/adjudication-auto-exec：「不推荐/不选/勿选/不作为」
# 等否定语境就近修饰的不计正向）；同义扩展不执行/不采纳/不可选/勿执行/
# 不要选/不可执行。中间词形态（否定词与提及间夹非分隔符词汇——「不再
# 推荐」「不推荐使用」「不建议使用」「不作为首选」等，item 5918cd28b609）
# 同表收录：后缀匹配按完整形态命中，紧邻形态仍由短词条兜底。
_NEGATION_PHRASES = (
    "不推荐", "不建议", "不选", "勿选", "不作为", "不采纳", "不执行",
    "不可选", "勿执行", "不要选", "不可执行",
    "不再推荐", "不再建议", "不推荐使用", "不建议使用", "不作为首选",
)
# 同级选项列表分隔符（否定词与提及间允许隔「不推荐 A/B」形态的兄弟选项
# 与标点空白；句号等终结符不入表——否定语境不跨句）
_LIST_SEPARATORS = " \t\r\n/、，,；;：:|&+·()（）[]【】\"'「」『』“”《》"
# 兄弟选项跳接上限（防病态长列表线性回扫）
_SIBLING_HOP_LIMIT = 6


def parse_alert_time(value) -> "datetime | None":
    """告警时间戳 → aware datetime；缺失/非法返回 None。

    解析单源走 timelib.parse_ts（timelib-consolidation：模块外禁直调
    fromisoformat）。admin_store 写侧恒 aware UTC（to_storage 单一 ``Z``
    后缀族），aware 输入语义不变；naive 形态仅来自外部直写的历史脏数据，
    按 timelib 唯一 naive 策略本地解读（本函数原私有实现的 naive→UTC 属
    唯一策略外的第二种 naive 解读，随迁移收拢）。
    """
    return parse_ts(str(value or "").strip())


def grace_anchor(rec) -> "datetime | None":
    """推荐可用时刻单源（design 决策 4）。

    ``arbiter_upgrade.upgraded_at``（arbiter 调查完成、推荐落账时刻）优先；
    无 upgrade 痕回退告警 ``created``。两者均不可解析返回 None（调用方跳过
    本轮，宁跳过勿以错锚执行）。
    """
    upgrade = rec.get("arbiter_upgrade") if isinstance(rec, dict) else None
    if isinstance(upgrade, dict):
        ts = parse_alert_time(upgrade.get("upgraded_at"))
        if ts is not None:
            return ts
    return parse_alert_time(rec.get("created")) if isinstance(rec, dict) else None


def _mention_negated(text: str, start: int, ids: list) -> bool:
    """``text[start:]`` 处的选项提及是否被否定语境就近修饰。

    回扫规则：从提及起点向前跳过列表分隔符；命中兄弟选项 token 则跳过并
    继续回扫（「不推荐 force_advance/abandon」对 abandon 构成否定修饰；
    兄弟 token 按 id 长度降序最长匹配优先，item 2d5ec64481d4）；跳接受
    ``_SIBLING_HOP_LIMIT`` 上界。随后取紧邻前缀判否定短语后缀命中
    （rstrip 分隔符——「不推荐 X」「不推荐：X」均命中；词表另含中间词
    形态，「不再推荐 X」「不推荐使用 X」「不作为首选 X」等夹非分隔符
    词汇的否定表述同样命中，item 5918cd28b609）。
    """
    i = start
    for _hop in range(_SIBLING_HOP_LIMIT):
        j = i
        while j > 0 and text[j - 1] in _LIST_SEPARATORS:
            j -= 1
        if j == i:
            break
        i = j
        sibling_hit = False
        # 最长匹配优先（item 2d5ec64481d4）：防互为后缀的选项 id 按告警
        # choices 快照原始顺序先吃短 id、在长 id token 内留下残缺前缀致
        # 否定短语后缀命中失败、被否定提及误判正向（当前注册表无互为
        # 后缀对，此为注册表演化的引擎侧护栏）
        for other in sorted(ids, key=len, reverse=True):
            if other and text[:i].endswith(other):
                i -= len(other)
                sibling_hit = True
                break
        if not sibling_hit:
            break
    prefix = text[:i].rstrip(_LIST_SEPARATORS)
    return any(prefix.endswith(p) for p in _NEGATION_PHRASES)


def _positive_mention_ids(ids: list, text: str) -> list:
    r"""推荐文本中获正向提及的选项 id 列表（保持入参序）。

    词边界匹配（``(?<![A-Za-z0-9_])…(?![A-Za-z0-9_])``）——防 ``abandon``
    子串误配更长相邻标识。边界只钉 ASCII 词字符（item ddb11254e5d8）：
    选项 id 全为 ASCII 标识，子串误配只可能来自 ASCII 词字符邻接；中文
    等非 ASCII 字符在 Unicode 语义下属 ``\w``，若按 ``\w`` 判界则「不推荐
    abandon」「选abandon」等 id 与中文紧邻形态整处漏配、明确推荐件永久
    滞留人工——中文紧邻视为合法分隔边界。多处提及任一处正向即计正向
    （否定修饰逐出现判定）。
    """
    positive = []
    for cid in ids:
        pattern = r"(?<![A-Za-z0-9_])" + re.escape(cid) + r"(?![A-Za-z0-9_])"
        for m in re.finditer(pattern, text):
            if not _mention_negated(text, m.start(), ids):
                positive.append(cid)
                break
    return positive


def _sole_choice_id(rec):
    """告警 ``choices`` 快照去重后恰一项时返回唯一选项 id，否则 None。

    单选项捷径的判定单点：快照缺失/为空/多项均返回 None（宁走保守的
    arbiter 文本指认路径）。与 extract_recommended_choice 内的快照清洗
    同口径（去重保序、非 dict 项忽略）。
    """
    if not isinstance(rec, dict):
        return None
    raw = rec.get("choices")
    if not isinstance(raw, list):
        return None
    seen: list = []
    for c in raw:
        if isinstance(c, dict):
            cid = str(c.get("id") or "").strip()
            if cid and cid not in seen:
                seen.append(cid)
    return seen[0] if len(seen) == 1 else None


def _recommendation_text(rec) -> str:
    """推荐文本单点（code-review item 9ca35f1737a9）。

    ``arbiter_upgrade.recommended_action`` 优先，顶层 ``recommended_action``
    回退兜历史形态（arbiter_upgrade 写点两者同步）——判据①前半门与
    extract_recommended_choice 多选项路径共用本单点，执行路径与老化路径
    对同一记录的推荐可得性判定不再分叉。
    """
    if not isinstance(rec, dict):
        return ""
    raw = rec.get("arbiter_upgrade")
    upgrade = raw if isinstance(raw, dict) else {}
    text = str(upgrade.get("recommended_action") or "").strip()
    if not text:
        text = str(rec.get("recommended_action") or "").strip()
    return text


def _resolve_via_registry(cid: str, rec: dict) -> tuple:
    """注册表单源复核解析（extract_recommended_choice 单/多选项两路径共用）。

    抽取自原先单选项捷径与多选项唯一正向命中路径各自内联的同一段
    「import resolve_choice → 解析 → 异常归不明确 / 拒绝归不明确」复核块
    （code-review item 3479ad3fc515）：后续调整拒绝口径（如新增
    signal_type 校验面）只改本助手一处，两路径不再同步漂移。行为与原
    两块逐字等价：返回 ``(resolved, reason)``，解析异常/拒绝时 resolved
    为 None 且 reason 为不明确原因文案，命中时 reason 为空串。
    """
    try:
        from core.dashboard.data.adjudication_choices import resolve_choice

        resolved, reason = resolve_choice(cid, str(rec.get("signal_type") or ""))
    except Exception as e:  # noqa: BLE001 — 注册表不可用按不明确处理（fail-safe）
        return None, f"注册表解析异常（{e}）"
    if resolved is None:
        return None, f"注册表解析拒绝（{reason}）"
    return resolved, ""


def extract_recommended_choice(rec) -> tuple:
    """告警记录 → ``(choice_id, 注册表解析选项, 跳过原因)``。

    判据①的单点实现，两级判定：

    - 单选项捷径（evo-add-adjudication-choice-coverage-and-stale-nudge
      事故迭代）：快照去重后恰一项时裁决空间退化，唯一选项即推荐——
      不要求 arbiter 文本指认（无 upgrade 痕或文本零/否定/多义提及的
      单选项件不再永久滞留人工；arbiter 的「选择」职能在单选项空间里
      无处着落，文本仅存调查叙述价值）。唯一性本身即「推荐明确」；
    - 多选项：推荐文本取 ``arbiter_upgrade.recommended_action``（无则
      回退 ``recommended_action`` 顶层字段——arbiter_upgrade 写点两者
      同步，顶层回退兜历史形态）。唯一正向命中方返回；零/多义命中
      返回 ``(None, None, 原因)``。

    命中项均经 ``resolve_choice`` 注册表单源复核解析（告警快照与注册
    表可能漂移——注册表后续收窄/改档时以注册表现值为准），拒绝解析
    按不明确处理。返回选项为注册表逐项拷贝（risk_tier 等档位声明随附）。
    """
    if not isinstance(rec, dict):
        # 非 dict 记录（外部直写异常形态）按推荐不明确返回，不抛
        # AttributeError 中断读侧装配（与 grace_anchor 防御口径对齐）
        return None, None, "告警记录形态异常（非 dict），无推荐可解析"
    raw_choices = rec.get("choices")
    if not isinstance(raw_choices, list):
        return None, None, "告警无 choices 快照"
    entries = []
    seen_ids = set()
    for c in raw_choices:
        if isinstance(c, dict) and str(c.get("id") or "").strip():
            cid = str(c["id"]).strip()
            if cid not in seen_ids:
                seen_ids.add(cid)
                entries.append(cid)
    if not entries:
        return None, None, "告警 choices 快照为空"
    if len(entries) == 1:
        cid = entries[0]
        resolved, reason = _resolve_via_registry(cid, rec)
        if resolved is None:
            return None, None, reason
        return cid, resolved, ""
    text = _recommendation_text(rec)
    if not text:
        return None, None, "无推荐文本（arbiter 未落账推荐）"
    positive = _positive_mention_ids(entries, text)
    if not positive:
        return None, None, "推荐文本对全部选项零正向提及"
    if len(positive) > 1:
        return None, None, f"推荐文本正向提及多个选项（{'/'.join(positive)}），判歧义"
    cid = positive[0]
    resolved, reason = _resolve_via_registry(cid, rec)
    if resolved is None:
        return None, None, reason
    return cid, resolved, ""


def auto_exec_projection(rec, grace_minutes=None) -> dict:
    """告警记录 → 自动执行展示投影（5.1 读侧透出，无 schema 变更）。

    供 Dashboard 派生 auto-executed 徽标（``executed``=handled_by 值为
    auto-policy）与 grace 倒计时（pending + 有明确推荐 + 可逆档时给出
    ``due_at``）。纯读函数，不改写记录。
    """
    cid, choice, reason = extract_recommended_choice(rec)
    anchor = grace_anchor(rec)
    executed = (
        isinstance(rec, dict)
        and str(rec.get("handled_by") or "") == AUTO_POLICY_ACTOR
    )
    due_iso = None
    if anchor is not None and cid and grace_minutes:
        try:
            due = anchor + timedelta(minutes=int(grace_minutes))
            due_iso = due.isoformat()
        except (TypeError, ValueError, OverflowError):
            due_iso = None
    from core.dashboard.data.adjudication_choices import choice_risk_tier

    return {
        "recommended_choice": cid,
        "risk_tier": choice_risk_tier(choice) if choice else None,
        "skip_reason": reason or None,
        "anchor_at": anchor.isoformat() if anchor else None,
        "due_at": due_iso,
        "executed": executed,
    }


class AdminAutoExecEngine:
    """pending 升级告警推荐项分级自动执行策略引擎（daemon 侧扫描环）。

    60s 轻量扫描（文件读 + 内存判据，design 决策 2）：逐条 pending 告警
    跑老化升级（2.3，可见性）与自动执行判定（2.1/2.2）；异常单条捕获
    隔离，永不阻塞其他车道。
    """

    INTERVAL_SECONDS = 60

    def __init__(self, config, project_root, logger, store=None,
                 interval_seconds=None):
        self.config = config
        self.project_root = project_root
        self.logger = logger
        # 构造期装配（注入优先、缺省自建；item 940e62f7f8fa）：缺省自建若
        # 留在 property 首访惰性建，则不在 _scan_lock 保护内——scan_once
        # 之外的调用方与后台线程并发首访时存在双建覆盖窗口；收口到
        # __init__ 单线程期一次建成，store 访问自此再无建实例通道
        if store is None:
            from core.admin_store import AdminStore

            store = AdminStore(project_root, logger)
        self._store = store
        self.interval_seconds = max(5, int(interval_seconds or self.INTERVAL_SECONDS))
        self._stop_event = threading.Event()
        # 引擎级扫描互斥：scan_once 可被 _loop 与手动触发并发进入，其
        # 「去重读→执行→留痕」是三个独立持库操作，跨步骤窗口无 AdminStore
        # 锁覆盖，双方都可在对方留痕落盘前读到「无 prior」致同一告警双重
        # 执行副作用（code-review item 5f451a88eda2）
        self._scan_lock = threading.Lock()
        # 生命周期锁（code-review item 25b943a48278）：start 的存活检查与
        # _thread 赋值非原子时并发 start 双建扫描线程、后者覆盖引用致首
        # 线程失管且 stop 只收口最后一个——检查+建线程收进同一临界区，
        # 不复用 _scan_lock（扫描互斥与线程生命周期语义分离，防锁语义混淆）
        self._lifecycle_lock = threading.Lock()
        self._thread = None
        self._disabled_logged = False
        # cap 熔断首轮留痕去重（per-spec 键；item ebc607b58e99：熔断态每轮
        # 同文案 info 刷屏，收为进入熔断态首轮一条，streak 回落清键再武装）
        self._cap_fuse_logged: set = set()
        # 跳过类判据首轮留痕去重（键=alert_id+判据站点；item 53ea003a86c3：
        # 推荐不明确/档位非可逆/载荷门/作用域门/共存更高档五个跳过站点对
        # 持续不满足的 pending 告警每轮同文案 info 刷屏，比照 cap 熔断站
        # _cap_fuse_logged 模式收为首轮一条、后续轮降 debug，条件消退清键
        # 再武装）
        self._skip_site_logged: set = set()
        # 执行器连续 skipped 记忆（item bc6ee272d49d）：skipped 出口零留痕，
        # 持续 skipped 的可逆档告警需据此放行老化升级可见性
        self._executor_skipped_streak: dict = {}
        # STATE 状态表按轮快照（evo-alert-disposition-closure-linkage 2.2：
        # 终态预检消费；scan_once 轮首复位，轮内逐告警零重复解析）
        self._specs_cache = _SPECS_CACHE_UNSET

    # ── 生命周期 ────────────────────────────────────────────────────

    @property
    def store(self):
        """AdminStore（构造期装配：注入优先、缺省自建；并发访问只读不建）。"""
        return self._store

    def start(self):
        """启动后台扫描线程（daemon 线程；重复 start 复用存活线程）。"""
        # item 25b943a48278：存活检查+建线程纳入 _lifecycle_lock 同一临界
        # 区；thread.start() 须留在锁内——未 start 的线程 is_alive() 为
        # False，锁外启动会留「建好未起、并发 start 再双建」的窄窗口
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop, name="fenix-harness-admin-auto-exec", daemon=True,
            )
            self._thread.start()
        self.logger.info(
            LOG_CHANNEL,
            f"裁决自动执行策略引擎已启动（扫描间隔 {self.interval_seconds}s）",
        )

    def stop(self):
        """收口扫描线程（daemon 收尾调用；有界 join 不阻塞关停）。"""
        # item 25b943a48278：同锁串行生命周期，与 start 互斥（_loop 不取
        # 本锁，有界 join 无死锁风险）
        with self._lifecycle_lock:
            self._stop_event.set()
            if self._thread is not None:
                self._thread.join(timeout=2.0)

    def _loop(self):
        # 首轮先睡一个间隔：避让 daemon 启动风暴，也让 pending 告警的
        # grace 判定基于稳定读数（错峰对齐其它后台环形态）
        if self._stop_event.wait(self.interval_seconds):
            return
        while not self._stop_event.is_set():
            try:
                self.scan_once()
            except Exception as e:  # noqa: BLE001 — 整轮兜底，引擎永不带崩主进程
                try:
                    self.logger.error(
                        LOG_CHANNEL, f"扫描轮异常（fail-open 本轮放弃）: {e}",
                    )
                except Exception:  # pragma: no cover — 日志通道死亡不再上抛
                    pass
            self._stop_event.wait(self.interval_seconds)

    # ── 扫描主流程 ──────────────────────────────────────────────────

    def scan_once(self) -> int:
        """单轮扫描：返回本轮实际自动执行次数（供测试断言/手动触发）。

        enabled=false 整体停用（零动作零噪音，回退纯人工语义）；存储读
        失败整轮放弃；单告警判定异常捕获隔离。后台环与手动触发并发进入
        时以引擎级 ``_scan_lock`` 串行化，防「去重读—执行—留痕」跨步骤
        窗口内同一告警双重执行副作用（code-review item 5f451a88eda2）。
        """
        with self._scan_lock:
            return self._scan_once_locked()

    def _scan_once_locked(self) -> int:
        """单轮扫描实体（调用方须已持 ``_scan_lock``）。"""
        cfg = ConfigLoader.get_auto_exec_config(self.config)
        if not cfg.get("enabled"):
            if not self._disabled_logged:
                self._disabled_logged = True
                self.logger.info(
                    LOG_CHANNEL, "auto_exec.enabled=false，引擎停用（纯人工语义）",
                )
            return 0
        self._disabled_logged = False
        # 轮首失效 STATE 快照缓存（2.2 终态预检的按轮生命周期）
        self._specs_cache = _SPECS_CACHE_UNSET
        try:
            records = self.store.read_all()
        except Exception as e:  # noqa: BLE001 — 读失败整轮放弃
            self.logger.warning(LOG_CHANNEL, f"告警存储读取失败本轮跳过: {e}")
            return 0
        from core.admin_store import ESCALATION

        pending = [
            r for r in records
            if r.get("kind") == ESCALATION and not r.get("handled")
        ]
        executed = 0
        for rec in pending:
            try:
                if self._process_alert(rec, records, pending, cfg):
                    executed += 1
            except Exception as e:  # noqa: BLE001 — 单条隔离（design 决策 7）
                self.logger.error(
                    LOG_CHANNEL,
                    f"告警 {rec.get('id')} 判定异常本轮跳过: "
                    f"{type(e).__name__}: {e}",
                )
        # 轮末回收已收敛告警的内存判据记账（item 145d79394edf）：三个去重/
        # 记账集合仅在判据条件消退时清键，告警被人工处置/闭环/移除后键已无
        # 消费路径（全部读写点都在本轮 pending 循环内、以「仍 pending」为
        # 前提），daemon 长跑下随历史告警数无界累积。轮末按本轮 pending 视
        # 图统一回收不在场键；误清（handled 经 reopen 通道回翻等）代价仅为
        # 去重再武装——重记一条首轮 info / skipped streak 重新累计 / 熔断留
        # 痕重记一条，无正确性影响，与「条件消退清键再武装」既有语义同向
        pending_ids = {str(r.get("id") or "") for r in pending}
        pending_specs = {str(r.get("spec") or "") for r in pending}
        # 键=alert_id:site（site 取自固定无冒号词表），rsplit 逆解 alert_id
        self._skip_site_logged = {
            k for k in self._skip_site_logged
            if k.rsplit(":", 1)[0] in pending_ids
        }
        self._executor_skipped_streak = {
            a: n for a, n in self._executor_skipped_streak.items()
            if a in pending_ids
        }
        self._cap_fuse_logged &= pending_specs
        return executed

    def _process_alert(self, rec, records, pending, cfg) -> bool:
        """单告警处理：老化升级（可见性）+ 自动执行判定。返回是否执行。

        老化去重须扫全量 ``records``（老化标记落 DISPOSITION 记录，不在
        pending 升级件集合内）；冲突判定只看同轮 ``pending`` 升级件。
        """
        self._maybe_aging_escalate(rec, cfg, records)
        return self._maybe_auto_exec(rec, pending, cfg)

    def _log_skip_once(self, alert_id: str, site: str, message: str) -> None:
        """跳过类判据 info 首轮留痕去重（item 53ea003a86c3）。

        同（alert_id+站点）键只在首轮 info 留痕，后续轮降 debug（60s 周期
        同文案刷屏收敛，与判据④ cap 熔断站 _cap_fuse_logged 同模式）；
        条件消退由调用方 discard 清键再武装。
        """
        key = f"{alert_id}:{site}"
        if key in self._skip_site_logged:
            self.logger.debug(LOG_CHANNEL, message)
            return
        self._skip_site_logged.add(key)
        self.logger.info(LOG_CHANNEL, message)

    # ── 2.1/2.2：自动执行判定与到点执行 ─────────────────────────────

    def _maybe_auto_exec(self, rec, pending, cfg) -> bool:
        """四判据全过且 grace 窗满 → 执行推荐 choice。返回是否执行。"""
        alert_id = str(rec.get("id") or "")
        spec = str(rec.get("spec") or "")
        # 判据①前半：推荐文本已落账。文本来源与 extract_recommended_choice
        # 多选项路径共用 _recommendation_text 单点（item 9ca35f1737a9）：
        # arbiter_upgrade 原位升级文本优先、顶层 recommended_action 回退兜
        # 历史形态——此前门只认 arbiter_upgrade 内文本，仅顶层推荐文本的
        # 历史形态多选项件在本执行路径被拦成永久等人工，而老化路径直调
        # extract 却能解析定档，两路判定分叉；收口单点后一致（仅顶层文本
        # 件 grace 窗自 created 起算，语义与 grace_anchor 回退一致）。
        # 单选项裁决空间豁免（evo-add-… stale-nudge 事故迭代，extract
        # 单选项捷径同依据）：唯一选项即推荐，arbiter 的选择职能无处着
        # 落——无调查痕的单选项件照走四判据余项（grace 窗自 created 起
        # 算，人工否决窗保留），不再永久滞留人工。
        sole_cid = _sole_choice_id(rec)
        if sole_cid is None and not _recommendation_text(rec):
            self.logger.debug(
                LOG_CHANNEL,
                f"告警 {alert_id} 无 arbiter 完整调查/推荐痕，等待人工",
            )
            return False
        # grace 窗（design 决策 4）：到期 = 推荐可用时刻 + grace_minutes
        anchor = grace_anchor(rec)
        if anchor is None:
            self.logger.warning(
                LOG_CHANNEL,
                f"告警 {alert_id} 时间戳不可解析（upgraded_at/created 均非法），跳过",
            )
            return False
        grace = timedelta(minutes=int(cfg.get(
            "grace_minutes", ConfigLoader.AUTO_EXEC_GRACE_MINUTES_DEFAULT)))
        due = anchor + grace
        if datetime.now(timezone.utc) < due:
            self.logger.debug(
                LOG_CHANNEL,
                f"告警 {alert_id} grace 窗未满（到期 {due.isoformat()}），跳过",
            )
            return False
        # 判据①后半：唯一正向命中方为「推荐明确」
        cid, choice, reason = extract_recommended_choice(rec)
        if cid is None:
            self._log_skip_once(
                alert_id, "ambiguous",
                f"告警 {alert_id} 推荐不明确（{reason}），跳过等人工",
            )
            return False
        self._skip_site_logged.discard(f"{alert_id}:ambiguous")
        # 判据②：推荐档位须为可逆自限档（缺档 terminal 兜底已在取档单点）
        from core.dashboard.data.adjudication_choices import (
            RISK_TIER_REVERSIBLE,
            choice_risk_tier,
        )

        tier = choice_risk_tier(choice)
        if tier != RISK_TIER_REVERSIBLE:
            self._log_skip_once(
                alert_id, "tier",
                f"告警 {alert_id} 推荐 {cid} 档位 {tier} 非 reversible-experiment，"
                "不自动执行等人工",
            )
            return False
        self._skip_site_logged.discard(f"{alert_id}:tier")
        # 载荷门（evo-add-… stale-nudge 事故迭代改起草通路）：requires_payload
        # 选项不再一律前置跳过——单选项裁决空间的唯一可逆出口（如
        # revise_scenario_reverify）常驻 requires_payload，一律跳过等于把
        # 该类告警永久让给人工。确定性起草：从盘上现行场景集构造载荷（不
        # 发明内容，重申现状解冻重验）；起草失败（场景文件缺失/非法/无
        # 该动作的确定性作者）→ 保持既有 skip 等人工。
        payload = ""
        if bool(choice.get("requires_payload", False)):
            payload = self._draft_choice_payload(spec, cid)
            if not payload:
                self._log_skip_once(
                    alert_id, "payload",
                    f"告警 {alert_id} 推荐 {cid} 为 requires_payload 选项且"
                    "载荷起草失败，跳过等人工",
                )
                return False
        self._skip_site_logged.discard(f"{alert_id}:payload")
        # 全局形态守卫（执行机器同款消费端防线的前置）：spec_scoped 动作对
        # 全局信号无 spec 可操作
        from core.dashboard.data.adjudication_choices import is_global_spec

        if bool(choice.get("spec_scoped", True)) and is_global_spec(spec):
            self._log_skip_once(
                alert_id, "scope",
                f"告警 {alert_id} 推荐 {cid} 为 spec 作用域动作而信号为全局形态"
                f"（spec={spec!r}），跳过",
            )
            return False
        self._skip_site_logged.discard(f"{alert_id}:scope")
        # 判据③：同 SPEC 无共存更高风险档 pending 告警
        conflict = self._higher_risk_conflict(rec, choice, pending)
        if conflict:
            self._log_skip_once(
                alert_id, "conflict",
                f"告警 {alert_id} 同 SPEC 存在共存更高档 pending 告警（{conflict}），"
                "跳过等人工一并处置",
            )
            return False
        self._skip_site_logged.discard(f"{alert_id}:conflict")
        # 判据④：本 SPEC 连续自动执行 < cap
        cap = int(cfg.get(
            "consecutive_max", ConfigLoader.AUTO_EXEC_CONSECUTIVE_MAX_DEFAULT))
        streak = self._consecutive_auto_exec(spec)
        if streak >= cap:
            # 熔断进入首轮 info 留痕，后续轮静默跳过（60s 周期同文案刷屏，
            # item ebc607b58e99；熔断态的持久可见性由 _maybe_aging_escalate
            # 对熔断态可逆档放行的老化升级记录负责）；streak 回落（人工留痕
            # 中断计数 / cap 放宽）即清键，再次熔断重新留痕
            if spec not in self._cap_fuse_logged:
                self._cap_fuse_logged.add(spec)
                self.logger.info(
                    LOG_CHANNEL,
                    f"spec '{spec or '（全局）'}' 连续自动执行已 {streak} 次"
                    f"（cap={cap}），转纯人工等待",
                )
            # 幂等补闭环不受 cap 熔断拦截（code-review item b896f0b4bc73）：
            # 熔断上界的是副作用执行次数，纯记账性质的闭环写回须照常收敛——
            # 前轮已执行成功但 _close_alert 写回失败的告警若被熔断拦住会长期
            # 滞留 pending，且 _maybe_aging_escalate 对熔断态放行的「不自动
            # 执行，等人工」老化文案对该已执行件失真。已 handled（含本轮补
            # 闭环成功）的件下轮不再 pending 进入本路径。读失败按不可判定
            # 静默跳过，下轮重试。
            try:
                _snap = self.store.read_all()
                _fresh = self._fresh_record(alert_id, _snap)
                if _fresh is not None and not _fresh.get("handled"):
                    self._replay_close_from_trace(rec, alert_id, cid, _snap)
            except Exception as e:  # noqa: BLE001 — 补闭环读失败下轮重试，不改熔断态返回
                self.logger.debug(
                    LOG_CHANNEL,
                    f"告警 {alert_id} 熔断态补闭环本轮跳过: {type(e).__name__}: {e}",
                )
            return False
        self._cap_fuse_logged.discard(spec)
        return self._execute(rec, cid, choice, payload=payload)

    def _higher_risk_conflict(self, rec, choice, pending) -> str:
        """判据③：返回共存更高档说明串（无共存返回空串）。

        「更高档」两路判据（design Open Questions 已核实口径）：共存 pending
        告警 severity 更高，或其选项集（经注册表读时解析）最高 risk_tier
        高于推荐档。两路任一命中即冲突——多件 pending 并存时整体让人工
        一并裁决，避免机器只看到局部。
        """
        spec = str(rec.get("spec") or "")
        if not spec:
            return ""  # 全局信号无「同 SPEC」共存概念
        from core.dashboard.data.adjudication_choices import (
            RISK_TIERS,
            choice_risk_tier,
            resolve_choice,
        )

        my_sev = _SEVERITY_RANK.get(str(rec.get("severity") or ""), 0)
        my_tier_rank = RISK_TIERS.index(choice_risk_tier(choice))
        self_id = str(rec.get("id") or "")
        for other in pending:
            if str(other.get("id") or "") == self_id:
                continue
            if other.get("handled"):
                # 轮初快照中本轮已闭环的件不计共存 pending（_execute 闭环
                # 成功时已回写快照 handled 标记，同轮判据③读到一致共存视图）
                continue
            if str(other.get("spec") or "") != spec:
                continue
            if _SEVERITY_RANK.get(str(other.get("severity") or ""), 0) > my_sev:
                return f"severity 更高的 {other.get('id')}"
            for c in (other.get("choices") or []):
                if not isinstance(c, dict):
                    continue
                resolved, _ = resolve_choice(
                    str(c.get("id") or ""), str(other.get("signal_type") or ""),
                )
                other_rank = RISK_TIERS.index(choice_risk_tier(resolved or c))
                if other_rank > my_tier_rank:
                    return f"更高档选项的 {other.get('id')}"
        return ""

    def _consecutive_auto_exec(self, spec: str) -> int:
        """本 SPEC 连续自动执行计数（判据④；处置留痕派生，零状态文件）。

        从最新处置留痕向前数 actor=auto-policy 连续段；人工/链出口留痕
        （无 actor 字段）中断计数；aging-watch 与 pending 在飞标记记录
        中性跳过（不是处置动作，不误计也不误重置）。spec 为空（全局信号）
        不早退豁免：留痕写侧对全局信号同样落 spec=""，按空串精确过滤即
        天然聚成单一全局计数域（与各 spec 域互不串扰），cap 熔断对全局
        连续自动执行同域生效。
        """
        try:
            records = self.store.read_all()
        except Exception:  # noqa: BLE001 — 计数不可得按 0 放行（执行器仍守约）
            return 0
        disp = [
            r for r in records
            if r.get("kind") == DISPOSITION
            and str(r.get("spec") or "") == spec
        ]
        # created 字典序即时间序（AdminStore 写侧 UTC 单一后缀族同款口径）
        disp.sort(key=lambda r: str(r.get("created") or ""))
        count = 0
        for r in reversed(disp):
            actor = str(r.get("actor") or "")
            status = str(r.get("status") or r.get("result") or "")
            if actor == AGING_ACTOR or status == "pending":
                continue
            if actor == AUTO_POLICY_ACTOR:
                count += 1
                continue
            break
        return count

    def _replay_close_from_trace(self, rec, alert_id: str, cid, snapshot) -> str:
        """幂等补闭环判定单点（code-review item b896f0b4bc73）。

        该告警已有非 failed auto-policy 留痕（前轮已执行成功但闭环写回失败/
        进程崩溃）时只补闭环、不重复副作用动作。snapshot 由调用方供给，
        本方法不做读盘。返回：
        - "closed"：已补闭环收口（含 _close_alert 与轮初快照 handled 同步）；
        - "absent"：无留痕或留痕 result=failed——按原流程继续（failed 留痕
          不拦重试也不补闭环，重试仍由判据④连续计数上界兜底）；
        - "undecided"：留痕读失败——调用方按不可判定跳过本轮勿盲执行。
        """
        try:
            prior = self._auto_exec_trace(alert_id, snapshot)
        except Exception as e:  # noqa: BLE001 — 去重读失败按不可判定跳过（勿重复执行）
            self.logger.warning(
                LOG_CHANNEL,
                f"告警 {alert_id} 执行留痕去重读失败本轮跳过: "
                f"{type(e).__name__}: {e}",
            )
            return "undecided"
        if (
            prior is not None
            and str(prior.get("result") or prior.get("status") or "") != "failed"
        ):
            action = str(prior.get("action_taken") or cid)
            self.logger.info(
                LOG_CHANNEL,
                f"告警 {alert_id} 已有 auto-policy 执行留痕（前轮执行未闭环），"
                f"跳过重复执行仅补闭环（action={action}）",
            )
            if self._close_alert(alert_id, action):
                # 补闭环成功即同步轮初 pending 快照 handled 标记：同轮同
                # SPEC 后续告警的判据③不再把已闭环件计为共存更高档 pending
                rec["handled"] = True
            return "closed"
        return "absent"

    def _draft_choice_payload(self, spec: str, cid: str) -> str:
        """requires_payload 选项的确定性载荷起草（自动车道载荷作者）。

        事故迭代前自动通道没有能产出载荷的作者（add-payload-authoring-
        and-verify-wip-isolation 提案定性），requires_payload 选项一律前置
        跳过——单选项裁决空间的唯一可逆出口被永久让给人工。本方法提供
        「重申现状」类确定性作者：不发明任何内容，把盘上现行场景集原样
        作为载荷回传执行器（执行器全量校验/预算门/成对落盘自身兜底），
        语义即「自动重申现行场景集并解冻重验」——env 阻塞件重申即申报
        环境已就绪的重试验，修订预算（上限 2→超限 frozen_manual 转人工）
        与执行失败留 pending 双层兜底收敛循环次数。

        返回载荷 JSON 文本；空串 = 无确定性作者或起草数据缺失（调用方
        保持 skip 等人工）。起草只读盘，不写任何文件。
        """
        if cid != "revise_scenario_reverify":
            return ""  # 其余 requires_payload 动作暂无确定性作者，保持等人工
        if not spec:
            return ""
        # spec 经 safe_component 净化后再拼路径（code-review item
        # c20265fab754，与 fast_track 预检读点同款口径）：spec 取自告警存储
        # （admin_alerts.json 属可被手改的文件），脏 spec（含 ../ 或绝对路径
        # 形态）直接拼接会读到 verify-progress 之外任意 test_scenarios.json
        # 并把其内容作为载荷交执行器；本文件对其余同源脏值（非 dict rec、
        # 脏 count 等）处处设防，路径成分同走统一净化口径。safe_component
        # 永不返回空串，无「净化失败」分支；病理名净化后与实际目录不一致
        # 时读不到文件，按既有 OSError 分支退空串走 skip 等人工，静默失效
        # 语义不变。
        from core.verify_engine.path_safety import safe_component

        path = (Path(self.project_root) / ".fenix" / "verify-progress"
                / safe_component(spec) / "test_scenarios.json")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        if not isinstance(raw, list) or not raw:
            return ""
        if not all(isinstance(s, dict) for s in raw):
            return ""
        payload = {
            "scenarios": raw,
            "reason": (
                "auto-exec: 单选项裁决空间自动重申现行场景集并解冻重验"
                f"（唯一选项 {cid}）"
            ),
            "fixture_files": [],
        }
        try:
            return json.dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""

    def _execute(self, rec, cid, choice, payload="") -> bool:
        """到点执行（2.2）：瞬时重读 → 单机器执行 → 留痕 → 闭环告警。"""
        alert_id = str(rec.get("id") or "")
        spec = str(rec.get("spec") or "")
        signal_type = str(rec.get("signal_type") or "")
        # 执行前瞬时重读（grace 窗竞态防线）：窗口内人工已处理（alert-resolve
        # 任一 choice / 标记已处理）即让位——先到先得，不产生重复处置留痕。
        # 单次全量读同时供给本处竞态检查与下方幂等去重（两条查均属执行前
        # 检查、之间无任何写副作用，合并读不放大竞态窗口；item 759200e8f986
        # 读盘放大）。判据④的 _consecutive_auto_exec 维持逐告警自读不复用
        # 快照：同轮同 SPEC 多件依次执行时，后者须读到前者刚落的处置留痕
        # 才能「连续计数」正确累积熔断，用轮初快照会漏计本轮已执行次数
        try:
            snapshot = self.store.read_all()
        except Exception as e:  # noqa: BLE001 — 执行前重读失败按缺失处理（勿盲执行）
            self.logger.warning(
                LOG_CHANNEL,
                f"告警 {alert_id} 执行前重读失败本轮跳过: "
                f"{type(e).__name__}: {e}",
            )
            return False
        fresh = self._fresh_record(alert_id, snapshot)
        if fresh is None:
            self.logger.info(
                LOG_CHANNEL, f"告警 {alert_id} 执行前重读已不存在，跳过",
            )
            return False
        if fresh.get("handled"):
            self.logger.info(
                LOG_CHANNEL,
                f"告警 {alert_id} 窗口内已被人工处理，跳过自动执行（先到先得）",
            )
            return False
        # 幂等去重（留痕即执行凭据）：该告警已有 actor=auto-policy 处置留痕，
        # 说明前轮已执行过本推荐但闭环未落（_close_alert 写回失败，或执行→
        # 留痕→闭环间隙进程崩溃）——不重复执行有副作用动作，只按前轮动作
        # 幂等补闭环（_close_alert 对已闭环件幂等返回 False）。留痕写失败/
        # 崩溃发生在留痕落盘之前的更内层窗口无留痕可查，不在本判据覆盖面
        # （不新增存储结构前提下的最大可收敛窗口）。判定单点在
        # _replay_close_from_trace（code-review item b896f0b4bc73，与判据④
        # 熔断分支共用同一收口）
        if self._replay_close_from_trace(rec, alert_id, cid, snapshot) != "absent":
            # "closed"＝已按前轮留痕补闭环收口；"undecided"＝留痕读失败，
            # 按不可判定跳过本轮勿盲执行——两态均结束本轮
            return False
        try:
            from core.admin_choice_exec import execute_choice_for_disposition
        except Exception as e:  # noqa: BLE001 — 执行机器不可用按失败放弃本轮
            self.logger.error(
                LOG_CHANNEL, f"执行机器导入失败 alert={alert_id}: {e}",
            )
            return False
        # 留痕依据文案：按推荐来源分形（单选项件无 arbiter 文本可引）
        if isinstance(fresh.get("arbiter_upgrade"), dict):
            basis = (
                f"auto-exec: arbiter 推荐 {cid}，grace 窗满自动执行"
                f"（触发告警 {alert_id}）"
            )
        else:
            basis = (
                f"auto-exec: 单选项裁决空间唯一选项 {cid}，grace 窗满自动"
                f"执行（触发告警 {alert_id}）"
            )
        disp = SimpleNamespace(
            choice_id=cid,
            choice_payload=str(payload or ""),
            actions_taken=basis,
            spec=spec,
            problem=str(fresh.get("description") or ""),
            run_id="",
        )
        signal = {"signal_type": signal_type, "spec": spec, "alert_id": alert_id}
        try:
            outcome = execute_choice_for_disposition(
                self.project_root, signal, disp, self.logger,
            )
        except Exception as e:  # noqa: BLE001 — 执行异常按失败留痕，不穿透
            self.logger.error(
                LOG_CHANNEL, f"自动执行异常 choice={cid} spec='{spec}': {e}",
            )
            outcome = {"ok": False, "skipped": False, "action": None,
                       "error": f"自动执行异常: {e}", "steps": []}
        if outcome is None or bool(outcome.get("skipped")):
            # 跳过形态未执行任何动作：不落留痕不闭环，告警保持 pending
            self.logger.info(
                LOG_CHANNEL,
                f"告警 {alert_id} 执行器跳过（{str((outcome or {}).get('error') or '未执行')}），"
                "保持 pending 等人工",
            )
            # 连续 skipped 记账（item bc6ee272d49d）：skipped 出口零留痕、
            # streak 恒 0，_maybe_aging_escalate 据此判「执行器不可达成」
            # 放行可逆档老化升级记录；实际执行（成功/失败留痕）即复位
            self._executor_skipped_streak[alert_id] = (
                self._executor_skipped_streak.get(alert_id, 0) + 1
            )
            return False
        self._executor_skipped_streak.pop(alert_id, None)
        ok = bool(outcome.get("ok"))
        action = str(outcome.get("action") or cid)
        error = str(outcome.get("error") or "")
        # 留痕与人工同构（DISPOSITION 记录同字段形态，design 决策 3）：
        # 仅 actor=auto-policy 与触发告警 id 不同；无 admin_run_id（循逐动作
        # 记录先例，不破坏在飞 = has_pending 判据）
        try:
            from core.admin_store import DISPOSITION

            self.store.append({
                "kind": DISPOSITION,
                "signal_type": signal_type,
                "spec": spec,
                "severity": fresh.get("severity"),
                "description": str(fresh.get("description") or ""),
                "action_taken": action,
                "result": "resolved" if ok else "failed",
                "error": "" if ok else (error or "执行失败"),
                "actor": AUTO_POLICY_ACTOR,
                "alert_id": alert_id,
                "choice_id": cid,
                "auto_exec": True,
            })
        except Exception as e:  # noqa: BLE001 — 留痕失败不阻塞闭环主链路
            self.logger.error(
                LOG_CHANNEL, f"自动执行留痕写入失败 alert={alert_id}: {e}",
            )
        if ok:
            if self._close_alert(alert_id, action):
                # 闭环成功即同步轮初 pending 快照 handled 标记（_close_alert
                # 改写的是存储重读对象，快照 dict 不会随之更新）：同轮同 SPEC
                # 后续告警的判据③不再把已闭环件计为共存更高档 pending，
                # 消除同轮保守跳过推迟一个扫描周期的延迟
                rec["handled"] = True
            self.logger.info(
                LOG_CHANNEL,
                f"自动执行成功 choice={cid} spec='{spec}' alert={alert_id} "
                f"(actor={AUTO_POLICY_ACTOR})",
            )
        else:
            # 失败不闭环：告警保持 pending 等人工（宁重复告警不静默）
            self.logger.error(
                LOG_CHANNEL,
                f"自动执行失败 choice={cid} spec='{spec}': {error or '执行失败'}"
                f"，告警保持 pending",
            )
        return ok

    def _fresh_record(self, alert_id: str, records=None):
        """按 id 瞬时重读告警记录（执行前竞态检查用；读失败按缺失处理）。

        ``records`` 传入时复用调用方快照（执行前单次全量读同时供给竞态
        检查与幂等去重，消单轮读盘放大）；缺省自读保持旧签名行为。
        """
        if records is None:
            try:
                records = self.store.read_all()
            except Exception:  # noqa: BLE001 — 读失败按缺失处理（宁可不做不误做）
                return None
        return next(
            (r for r in records if str(r.get("id") or "") == alert_id), None,
        )

    def _auto_exec_trace(self, alert_id: str, records=None):
        """该告警已存在的 actor=auto-policy 处置留痕（无则 None）。

        幂等去重判据单点（走查 AdminStore 既有记录面，零新增存储结构）：
        本引擎是 auto-policy actor 的唯一写点，留痕在场的告警必已经历过
        一次自动执行。读失败由调用方按不可判定跳过（勿重复执行）。
        ``records`` 传入时复用调用方快照不重复读盘（item 759200e8f986）。
        返回匹配集中最新一条（不依赖快照预排序方向——显式按 created 升序
        排后取尾条，与 _consecutive_auto_exec 口径对齐；item e4bfd0fa19e6：
        read_all 快照本即 created 降序最新在前，旧实现对其再 reversed 恰取
        到最旧留痕）：失败→重试成功序列下以最新留痕为幂等判据，不回看已
        失效的旧 failed 留痕重复执行副作用。
        """
        from core.admin_store import DISPOSITION

        if records is None:
            records = self.store.read_all()
        matched = [
            r for r in records
            if (
                r.get("kind") == DISPOSITION
                and str(r.get("alert_id") or "") == alert_id
                and str(r.get("actor") or "") == AUTO_POLICY_ACTOR
            )
        ]
        if not matched:
            return None
        # created 字典序即时间序（AdminStore 写侧 UTC 单一后缀族同款口径）
        matched.sort(key=lambda r: str(r.get("created") or ""))
        return matched[-1]

    def _close_alert(self, alert_id: str, action: str) -> bool:
        """自动执行成功后的告警闭环：handled_by=auto-policy（5.1 徽标派生键）。

        经 ``update_records`` 公开批量改写入口单次排他锁内闭环（仅未处理
        ESCALATION 条目生效——人工先到先得在本写点同样成立，幂等）。
        id 比较先 str 归一（与 _fresh_record/_higher_risk_conflict 同口径，
        防告警 id 以非字符串形态落盘时静默失配）；闭环未命中任何
        ESCALATION 记录或 corrupt 拒写未落盘时记 warning 留痕，避免告警
        静默滞留 pending。
        """
        from core.admin_store import ESCALATION

        matched = []

        def mutate(records):
            changed = False
            for r in records:
                if (
                    str(r.get("id") or "") == alert_id
                    and r.get("kind") == ESCALATION
                ):
                    matched.append(r)
                    if not r.get("handled"):
                        r["handled"] = True
                        r["handled_at"] = datetime.now(timezone.utc).isoformat()
                        r["handled_by"] = AUTO_POLICY_ACTOR
                        r["action_taken"] = action
                        changed = True
            return changed

        try:
            result = self.store.update_records(mutate)
        except Exception as e:  # noqa: BLE001 — 闭环失败留痕不静默
            self.logger.error(
                LOG_CHANNEL, f"告警 {alert_id} 闭环写回失败: {e}",
            )
            return False
        if result:
            return True
        if result is None:
            # corrupt 拒写（update_records 显式契约返回 None）：fn 已在内存
            # 生效但记录未落盘，闭环丢失——非静默不闭环，warning 留痕
            self.logger.warning(
                LOG_CHANNEL,
                f"告警 {alert_id} 闭环写回被拒（存储 corrupt 拒写），"
                "保持 pending 等人工",
            )
            return False
        if matched:
            # 命中但已闭环（人工先到先得幂等让位）：既有语义静默返回 False
            return False
        self.logger.warning(
            LOG_CHANNEL,
            f"告警 {alert_id} 闭环未生效（未命中未处理 ESCALATION 记录或"
            "写回被拒），保持 pending 等人工",
        )
        return False

    def _specs_snapshot(self):
        """STATE 状态表按轮快照（终态预检消费；读失败缓存 None）。

        scan_once 轮首复位（_SPECS_CACHE_UNSET 哨兵），轮内逐告警共享同一
        次解析结果——终态预检在升级候选在场时才触发，频次受既有扫描节拍
        约束（design 风险对策），不新增常态读盘。
        """
        if self._specs_cache is _SPECS_CACHE_UNSET:
            try:
                from core.dashboard.data.state import parse_state

                self._specs_cache = parse_state(self.project_root)
            except Exception:  # noqa: BLE001 — 读失败按「无法确认」保守处理
                self._specs_cache = None
        return self._specs_cache

    def _spec_status_terminal(self, spec) -> bool:
        """主体 spec 终态预检（evo-alert-disposition-closure-linkage 2.2/R4）。

        返回 True = 主体已终态（done/pushed，TERMINAL_SPEC_STATUSES 同口径）
        ——调用方跳过升级；False = 未终态或无法确认（spec 缺失/None/global/
        不在状态表/STATE 读取失败）——保守维持既有升级行为，不误跳过
        （「无法确认即升级」与 auto-exec 引擎 fail-open 纪律同向：误跳过的
        代价是吞掉真告警的可见性，误升级的代价只是多一条留痕）。
        """
        name = str(spec or "")
        if not name or name == "global":
            return False  # daemon 级/无主体：无法确认终态
        specs = self._specs_snapshot()
        if not specs:
            return False
        entry = specs.get(name)
        if not isinstance(entry, dict):
            return False  # spec 不在状态表：无法确认终态
        from core.alert_lifecycle import TERMINAL_SPEC_STATUSES

        return str(entry.get("status") or "") in TERMINAL_SPEC_STATUSES

    # ── 2.3：human-only 档老化升级 ──────────────────────────────────

    def _maybe_aging_escalate(self, rec, cfg, records) -> None:
        """pending 超阈值（2h/6h 两档）的 human-only 告警写升级活动记录。

        只做可见性不执行动作（design 决策 8）。定档口径与自动执行一致
        （唯一正向命中的推荐档位）；推荐歧义/无调查痕的告警语义未定档，
        不写（避免不可判件刷屏）。同告警同档去重（引擎 60s 一轮，不去重
        会每分钟刷一条）；warning→critical 随老化递进各记一条。
        可逆档缺省不写（grace 窗自动执行语义负责）；例外：自动执行通道
        对该告警「实际不可达成」的失效形态已超老化阈值时放行升级记录，
        补 grace 语义失效的可见性空隙（item ebc607b58e99）——requires_payload
        载荷门与 spec_scoped×全局信号作用域门（永久拦截：自动执行永不
        发生、streak 恒 0、cap 永不熔断）或判据④ cap 熔断态、执行器连续
        skipped（skipped 出口零留痕同致 streak 恒 0、cap 永不熔断，item
        bc6ee272d49d）；判据③共存
        更高档冲突属瞬态不放行。失效检查后置（仅对已超阈值的可逆档做
        判定），纯内存永久门短路在前，streak 读盘最后（常态零额外读盘）。
        """
        cid, choice, _reason = extract_recommended_choice(rec)
        if cid is None:
            return
        from core.dashboard.data.adjudication_choices import (
            RISK_TIER_REVERSIBLE,
            choice_risk_tier,
            is_global_spec,
        )

        tier = choice_risk_tier(choice)
        # evo-alert-disposition-closure-linkage 2.2（R4）：主体 spec 存在性/
        # 终态预检（年龄计算前）——主体已终态即跳过升级（aging 可见性对已
        # 终态主体失去意义：pending 无法再被人工处置为有效动作），并静默
        # 闭合本告警名下 aging 派生的未处理 DISPOSITION 痕迹（写
        # close_cause=CLOSED_BY_TERMINAL_SPEC 留痕；幂等，重复轮次零写回）。
        # MUST NOT 关闭源 escalation/signal——源告警是否仍需人工判断不由
        # 主体终态单独决定。spec 缺失/None/global/STATE 不可读视为「无法
        # 确认」，维持既有升级行为不误跳过。
        alert_id = str(rec.get("id") or "")
        if self._spec_status_terminal(rec.get("spec")):
            try:
                closed = self.store.close_aging_disposition_traces(
                    alert_id,
                    f"主体 spec {rec.get('spec')} 已终态，跳过老化升级并闭合 "
                    "aging 痕迹（源告警不动，留人工判断）",
                )
            except Exception as e:  # noqa: BLE001 — 痕迹闭合失败不影响跳过
                closed = 0
                self.logger.warning(
                    LOG_CHANNEL,
                    f"aging 痕迹闭合失败 alert={alert_id}: "
                    f"{type(e).__name__}: {e}",
                )
            if closed:
                self.logger.info(
                    LOG_CHANNEL,
                    f"主体 spec 已终态，闭合告警 {alert_id} 名下 aging 痕迹 "
                    f"{closed} 条（源告警不动）",
                )
            return
        created = parse_alert_time(rec.get("created"))
        if created is None:
            return
        age_min = (datetime.now(timezone.utc) - created).total_seconds() / 60.0
        warn = int(cfg.get(
            "aging_warning_minutes",
            ConfigLoader.AUTO_EXEC_AGING_WARNING_MINUTES_DEFAULT))
        crit = int(cfg.get(
            "aging_critical_minutes",
            ConfigLoader.AUTO_EXEC_AGING_CRITICAL_MINUTES_DEFAULT))
        if age_min >= crit:
            level, minutes, severity = "critical", crit, "critical"
        elif age_min >= warn:
            level, minutes, severity = "warning", warn, "major"
        else:
            return
        if tier == RISK_TIER_REVERSIBLE:
            # 可逆档由 grace 窗自动执行语义负责，不走老化升级；但自动执行
            # 通道对该告警「实际不可达成」时该语义失效（永不被自动执行、
            # 保持 pending 等人工且无任何持久可见性）——放行升级记录补
            # 可见性空隙。四类失效：requires_payload 载荷门与 spec_scoped×
            # 全局信号作用域门（永久拦截：自动执行永不发生、streak 恒 0、
            # cap 永不熔断）、判据④ cap 熔断（streak 回落熔断解除后回到
            # grace 窗语义，不再新增老化记录，同档去重不回删既有痕）、
            # 执行器连续 skipped（人类拍板面专属拒绝等 skipped 出口零留痕
            # 同致 streak 恒 0、cap 永不熔断，item bc6ee272d49d）。
            # 判据③共存更高档冲突属瞬态（冲突消退即恢复 grace 窗语义），
            # 维持现状不放行（aging-watch 留痕在连续计数走查中中性跳过，
            # 不影响判据④记账）
            spec = str(rec.get("spec") or "")
            # 纯内存永久门短路在前（命中即免 streak 读盘），streak 读最后
            payload_blocked = bool(choice.get("requires_payload", False))
            scope_blocked = (
                bool(choice.get("spec_scoped", True)) and is_global_spec(spec)
            )
            if payload_blocked or scope_blocked:
                pass  # 永久门使自动执行不可达成，直接放行老化升级记录
            elif self._executor_skipped_streak.get(alert_id, 0) >= (
                _EXECUTOR_SKIPPED_ROUNDS
            ):
                # 执行器连续 skipped 同属「自动执行不可达成」（skipped 出口
                # 零留痕、streak 恒 0、cap 永不熔断，item bc6ee272d49d），
                # 放行老化升级记录
                pass
            elif self._consecutive_auto_exec(spec) < int(
                cfg.get(
                    "consecutive_max",
                    ConfigLoader.AUTO_EXEC_CONSECUTIVE_MAX_DEFAULT,
                )
            ):
                return
        marker = f"aging-escalated:{level}"
        # 去重：已读记录单次遍历（本轮读数即权威——写点唯一为本引擎）
        for r in records:
            if (
                r.get("kind") == DISPOSITION
                and str(r.get("alert_id") or "") == alert_id
                and str(r.get("action_taken") or "") == marker
            ):
                return
        try:
            # DISPOSITION 走模块级单源导入（c49bdef0961e）；此函数上方去重
            # 循环已引用该名，函数内再局部 import 会把整个函数作用域的
            # DISPOSITION 变成局部变量，触发先使用后绑定的 UnboundLocalError。
            self.store.append({
                "kind": DISPOSITION,
                "signal_type": rec.get("signal_type"),
                "spec": rec.get("spec"),
                "severity": severity,
                "description": (
                    f"告警老化升级（{level}）：pending 超 {minutes} 分钟仍未"
                    f"人工处置（推荐 {cid}，{tier} 档不自动执行，等人工）"
                ),
                "action_taken": marker,
                "result": "aging",
                "actor": AGING_ACTOR,
                "alert_id": alert_id,
                "choice_id": cid,
            })
        except Exception as e:  # noqa: BLE001 — 可见性写点失败不影响主流程
            self.logger.warning(
                LOG_CHANNEL, f"老化升级活动记录写入失败 alert={alert_id}: {e}",
            )
            return
        self.logger.warning(
            LOG_CHANNEL,
            f"告警 {alert_id} 老化升级（{level}，pending "
            f"{int(age_min)} 分钟，推荐 {cid}，{tier} 档不自动执行）"
            "——只做可见性，等人工",
        )
