"""spec_integrity.py — 派发前内容完整性闸门（add-spec-content-integrity-gate）。

空 spec 目录（`spec/changes/<spec>/` 无实质内容）仍会被派发 implementer 盲目
实现、烧满实现预算后才被预算闸门拦下——scheduling-showcase 夹具实证 c-sched-set /
c-sched-clear 两条空占位 spec 各盲跑 6 个 run。本模块在派发前提供「内容」维度
闸门，与既有「次数」维度闸门（ImplBudget._check_impl_budget_exhausted）同层
并列（design D1）。

设计要点（design D2/D3/D4/D5）：
- ``spec_has_content`` 纯函数：`proposal.md` / `design.md` / `tasks.md` /
  `specs/**/*.md` 任一存在即视为有内容，宽松到覆盖全部合法形态（早期 draft
  可能只有 proposal），同时拦得住「空目录 / 只有无关文件」的异常；
- 读目录 IO 异常保守放行（记 WARNING 不误伤）：闸门的目标是拦空 spec，
  不是卡死派发；
- ``check_spec_content_missing`` 闸门方法：命中即 blocked + 结构化 frozen 标记
  + human-escalation 告警（signal_type=spec_content_missing, severity=major），
  复用预算闸门的冻结范式；已是 blocked 幂等不重复告警但仍拒绝重派。
  alert-noise-governance 分类修正（2026-09-23）：入口对终态（done/pushed，
  含 spec 文本 archived 拼写）短路——已交付/归档 spec 不因目录内容缺失被
  反向冻结（c-sched-set 实证：实现已合并、验证 25/25 通过，外部 STATE 重置
  打回 ready 后仍被按「空 spec」冻结并挂反向 major 告警）；目录仅存
  verification-report.md 时改产独立信号 ``spec_delivered_no_content``（不
  冻结、文案引导人工裁决，自带幂等短路防告警风暴），无验证报告才走既有
  冻结路径。
  frozen 标记不可省（scheduling-showcase 夹具回归）：admin_monitor 的
  blocked_stuck 豁免只看 ``frozen`` 字段 / error 前缀 ``frozen:`` / error 含
  「用户指令」三者，闸门自有文案一条都不占——缺标记时冻结满
  ``admin.escalation_cooldown_minutes``（默认 60 分钟）即自动召唤一次
  Administrator agent run（夹具实证两次：admin-c-sched-set-1789106554 /
  admin-c-sched-clear-1789199472，309KB / 348KB 转写纯浪费）。同层先例为
  env 阻塞冻结（verification.py）：同样写 ``frozen: True`` + 自有文案。

模块落点独立文件（design D5）：与 budget.py 同层并列，未来若需按项目白名单
扩展判定不污染预算计数逻辑。
"""

import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from core.timelib import parse_ts

# 可传播到 Fenix Harness 已挂载 handler 的结构化日志器（fix-robustness-edge-cases 3.1：
# 收敛旁路裸 getLogger("pm_engine")，保证 WARNING 落入 fenix-harness.log）
_logger = logging.getLogger("fenixd.pm_engine.spec_integrity")

# 「已交付未落盘」独立信号（alert-noise-governance 1.2）：目录无认可内容但
# 存在 verification-report.md 时，替代 spec_content_missing 的 signal_type。
# 闭环条件映射见 core/alert_lifecycle.py（spec_delivered_adjudicated）。
SPEC_DELIVERED_NO_CONTENT_SIGNAL = "spec_delivered_no_content"

# 「已交付未落盘」判定凭据：验证链落盘的验证报告（core/verify_report.py
# 写入 spec/changes/<spec>/verification-report.md）。它是验证产物而非 spec
# 起草内容，故只作分类凭据、不进 spec_has_content 认可名单（见其注释）。
_DELIVERED_REPORT_FILENAME = "verification-report.md"

# ── 存量幽灵条目结构性清退（fix-legacy-ghost-spec-entry-reclaim）──────
# 常量名单点定义（对齐 IMPL_RUN_BUDGET_USED_FIELD 家族惯例：模块级大写常量
# + 注释块，pm_engine 与测试断言同源引用，避免字面量漂移）：
# - GHOST_ENTRY_FRESHNESS_MINUTES：幽灵指纹新鲜度豁免窗（design D2 条件 3）
#   ——条目 created 距今不足该窗的豁免不清退：物化与注册间存在理论竞态窗口，
#   新条目不立即清退、留待下一轮对账（零误杀取向）。
# - GHOST_RECLAIM_LEDGER_KIND：台账留痕 kind 字面量（写侧与测试断言同源）。
# - GHOST_RECLAIM_SIGNAL_TYPE：聚合告警 signal_type（幂等防重判据同源；
#   未注册闭环条件 → 永不自动闭环，人工 handled 收口，保守默认）。
# - GHOST_RECLAIM_LEDGER_FILENAME：台账落盘文件名（<project>/.fenix/ 下
#   append-only jsonl，对齐 maintenance_log.jsonl / arbiter_ledger.jsonl
#   既有台账先例；.fenix 运行时目录不入库）。
GHOST_ENTRY_FRESHNESS_MINUTES = 30
GHOST_RECLAIM_LEDGER_KIND = "ghost-entry-reclaimed"
GHOST_RECLAIM_SIGNAL_TYPE = "ghost_entry_reclaimed"
GHOST_RECLAIM_LEDGER_FILENAME = "ghost_reclaim_ledger.jsonl"

# - _GHOST_GIT_PROBE_BUDGET_S：单轮对账 git 探测总量预算（code-review
#   f07703eed1e6）——detect_ghost_entries 在循环内逐条串行 spawn
#   ``git log --all``（timeout=15/次），存量异常项目（大量空占位 spec）叠加
#   git 缺失/仓库异常时每条都等满超时，单轮最坏耗时 = 候选数 × 15s，经
#   full_scan 周期调用拉长整轮扫描。累计探测耗时超预算后剩余候选本轮跳过
#   （保守不清退，下轮对账继续）。实际仓库 git 正常时单次毫秒级，预算仅
#   封顶异常形态。
_GHOST_GIT_PROBE_BUDGET_S = 30.0

# - _ILLEGAL_NAME_SKIP_LINE_SUFFIX：非法路径成分条目在聚合告警中的固定行尾
#   文案（code-review c45bc444670c）。写侧两处（_send_ghost_reclaim_alert
#   主清单行与 _append_ghost_reclaim_delta 增量行）与解析侧后缀（后者靠
#   行尾后缀从在案告警文本中精确提取已列条目名做幂等去重）均由本常量单源
#   派生——三处独立维护时任一处措辞改写即匹配恒失配，同一非法名条目的
#   增量块逐轮重复并入在案告警（description/evidence 无界增长），正是
#   905b7836854c 要防的形态。改措辞只改此一处；行格式「- <名>」+ 本后缀
#   须整体保持（对齐 promotion.py TASKS_LINT_MSG_PREFIX 单源先例）。
_ILLEGAL_NAME_SKIP_LINE_SUFFIX = (
    "：spec 名含非法路径成分，保守跳过不清退，待人工处置"
)

# spec 名路径安全白名单（code-review bf17492bd055）：STATE.md 为人工可编辑
# 数据源，spec_name 会被直接拼进 spec/changes/<spec_name>/ 路径；放行路径
# 分隔符或 ``..`` 成分会令内容判定探测 changes 之外的目录（越界目录恰有
# 内容时误放行派发、或反向误冻结）。白名单比 core/spec_naming.py 的 kebab
# 权威正则宽松（不绑定命名契约、只卡路径安全），合法 kebab 名恒通过。
_SPEC_NAME_PATHSAFE_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _is_safe_spec_name(spec_name) -> bool:
    """spec 名路径合法性：仅单个安全路径成分，杜绝 ``..`` 与分隔符越界。"""
    if not isinstance(spec_name, str) or _SPEC_NAME_PATHSAFE_RE.match(spec_name) is None:
        return False
    # 正则已排除路径分隔符与空名；再排除 ``..`` 成分与前导点隐藏名
    return not spec_name.startswith(".") and ".." not in spec_name


def spec_has_content(project_root, spec_name: str) -> bool:
    """判定 spec 目录是否含实质内容（纯函数，design D2）。

    Args:
        project_root: 项目根（Path 或可转 Path 的路径）。
        spec_name: spec 名，对应 ``spec/changes/<spec_name>/`` 目录。

    Returns:
        True = 有实质内容（或读目录异常保守放行）；
        False = 目录不存在 / 目录为空 / 无常驻 spec 内容文件 /
        spec 名含非法路径成分（不拼越界路径判定，保守按无内容）。
    """
    if not _is_safe_spec_name(spec_name):
        # STATE.md 人工可编辑（bf17492bd055）：含 ``..``/路径分隔符的名字不拼
        # 路径探测，保守按「无内容」处理——闸门下游既有语义接管（blocked 短路/
        # 终态豁免交派发层状态机拒绝/非终态冻结），不做越界冻结或放行判定。
        _logger.warning(
            "spec 名含非法路径成分，按无内容保守处理: %r",
            spec_name,
        )
        return False
    spec_dir = Path(project_root) / "spec" / "changes" / spec_name
    try:
        if not spec_dir.is_dir():
            return False
        # 四选一判定：proposal / design / tasks / specs/**/*.md 任一存在即满足。
        # alert-noise-governance 1.3：verification-report.md 刻意 NOT 进认可
        # 名单——它是验证链落盘的产物（core/verify_report.py），不是 spec 起
        # 草内容。若纳入，外部 STATE 重置把已交付 spec 打回 ready 后，派发
        # 内容判据即被遗留的报告文件「凭空满足」，实现 run 会对已合并成果盲
        # 目重实现（09-12 实证：06:33Z 重置 → 盲目重实现 05:42Z 已合并成果）。
        # 报告在场走 check_spec_content_missing 的「已交付未落盘」分类分支。
        for name in ("proposal.md", "design.md", "tasks.md"):
            if (spec_dir / name).is_file():
                return True
        specs_dir = spec_dir / "specs"
        if specs_dir.is_dir():
            # specs/ 子目录递归扫 *.md：覆盖只有 specs/ 无三文档的形态
            # is_file() 过滤：rglob 同时命中名为 *.md 的目录，空目录不可伪造有内容
            if next((p for p in specs_dir.rglob("*.md") if p.is_file()), None) is not None:
                return True
        return False
    except OSError:
        # 读目录异常保守放行：权限/临时不可达下宁可放行让预算闸门兜底
        _logger.warning(
            "读取 spec 目录失败（保守放行）: %s",
            spec_dir,
        )
        return True


def ghost_reclaim_ledger_path(project_root) -> Path:
    """幽灵清退台账路径（<project>/.fenix/ghost_reclaim_ledger.jsonl）。"""
    return Path(project_root) / ".fenix" / GHOST_RECLAIM_LEDGER_FILENAME


def git_path_has_commits(project_root, spec_name: str) -> bool:
    """git 全历史对 ``spec/changes/<spec_name>`` 是否有过提交（design D2 条件 2）。

    判据即 design 字面：``git -C <project_root> log --all --
    spec/changes/<name>`` 输出为空 = 全历史零提交。已归档/曾提交后目录被误删
    的条目历史仍在（输出非空），不会命中指纹——只清退「从未立项过」的裸注册
    产物。

    Returns:
        True = 有提交（指纹条件 2 不成立，不清退）；
        False = 零提交（条件成立）；
        git 不可用 / 超时 / 非零退出（含非 git 目录）时保守返回 True——
        「无法证明零提交」不得作为清退依据（零误杀取向）。
    """
    import subprocess

    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(project_root),
                "log",
                "--all",
                "--",
                f"spec/changes/{spec_name}",
            ],
            capture_output=True,
            # errors="replace"（code-review item fa51caa25359，与
            # engine._git_commit/_git_porcelain_lines 的 022c2e4ced2a 先例
            # 同款）：text=True 缺省按 locale 严格解码，git log 输出含非
            # UTF-8 字节的提交信息/路径时抛 UnicodeDecodeError（ValueError
            # 族，不在下方 except 元组），异常从 detect_ghost_entries 逐条
            # 循环冒出中止整轮对账且坏提交持续在场——每轮 full_scan 的
            # 幽灵清退均失败。替换坏字节保守判读，不清退取向不变。
            text=True, encoding="utf-8", errors="replace",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        # git 缺失（FileNotFoundError）/超时等：保守按「有历史」不清退
        return True
    if proc.returncode != 0:
        # 非 git 目录 / 裸仓库无提交等：输出空但失败原因不可辨，保守不清退
        return True
    return bool(proc.stdout.strip())


def entry_age_minutes(entry, now: datetime) -> "float | None":
    """STATE 条目 created 距今分钟数；created 缺失/非法返回 None（不可判龄）。"""
    created = parse_ts(str(entry.get("created") or ""))
    if created is None:
        return None
    if created.tzinfo is None:
        # STATE.md 是人工可编辑数据源，created 可能被手写/外部工具写成无偏移
        # 的 naive 串：parse_ts 已按 timelib 唯一策略（naive=本地时区）解读但
        # 不附 tzinfo，此处补本地 tzinfo 归一为 aware 再相减（对齐
        # evolution._parse_iso 的 astimezone 归一口径）——否则与 aware now
        # 直接相减抛 TypeError，异常从 detect_ghost_entries 逐条循环冒出，
        # 整轮幽灵清退对所有条目失败。
        created = created.astimezone()
    return (now - created).total_seconds() / 60.0


class SpecIntegrityGate:
    """内容完整性闸门组件（design D1/D4，与 ImplBudget 同型）。

    ``_pm`` 门面回引：组件内非自有状态/方法经 ``self._pm.X`` 访问
    （refactor-core-packages design D3 规则 3），保住门面实例上的测试补丁缝。
    """

    def __init__(self, pm):
        self._pm = pm

    def check_spec_content_missing(self, spec_name: str) -> bool:
        """派发前校验 spec 目录有无实质内容（design D1/D4）。

        无内容且状态非 blocked 时执行冻结处置：``update_spec(status=blocked,
        frozen=True, error=内容缺失)`` + ``_send_human_escalation_alert(
        signal_type=spec_content_missing, severity="major")``。冻结标记使
        admin_monitor 的 blocked_stuck 豁免生效（自动链路对 status 的改写亦被
        StateMachine 的冻结保护剥离），唯一出路是补内容后人工 unfreeze_spec。

        alert-noise-governance 分类修正：
        - 终态（done/pushed/archived）短路——不冻结、不出 spec_content_missing；
        - 目录仅存 verification-report.md 走「已交付未落盘」分类——不冻结、
          改产 spec_delivered_no_content 引导人工裁决，派发仍被拦（返回 True）。

        Returns:
            True = 已拦（spec 因内容缺失被冻结 / blocked 幂等 / 已交付未落盘）；
            False = 有内容 / 终态豁免 / IO 异常保守放行，调用方继续派发。
        """
        if spec_has_content(self._pm.project_root, spec_name):
            return False

        # [fenix-ignore:e55afea2a5a6] read_one 经 read_all → _normalize_entries 已过滤非 dict 条目（core/state_machine.py read_all 防御层），返回值只可能是 dict 或 None（None 由 or {} 兜底），entry.get 不会抛 AttributeError
        entry = self._pm.state_machine.read_one(spec_name) or {}
        status = entry.get("status")
        if status == "blocked":
            # 已冻结（可能由本闸门或其它闸门触发）：不重复告警，但仍阻止重派
            return True

        # 终态口径（alert-noise-governance 1.1）复用 alert_lifecycle 权威常量
        # （done/pushed，另含 spec.md 场景文本的 archived 拼写，向前兼容），
        # 不再手抄副本——权威集合扩容时本闸门自动跟随，避免口径漂移。
        from core.alert_lifecycle import DELIVERED_ADJUDICATED_TERMINAL_STATUSES as _TERMINAL
        if status in _TERMINAL:
            # 终态豁免（alert-noise-governance 1.1，design D1）：已交付/归档
            # spec 不因目录内容缺失被反向冻结、不产 spec_content_missing——
            # 外部 STATE 重置把已交付 spec 打回后按「空 spec」冻结，处置方向
            # 与事实相反（c-sched-set 实证：实现已合并、验证 25/25 通过仍被
            # 冻结挂 major 告警，gate-delivered-spec-exemption 登记链）。
            # **终态豁免不等于放行派发**：本分支只免「冻结 + 告警」处置，不
            # 新增任何派发放行语义——非终态「已交付未落盘」目录的派发拦截由
            # 下方分类分支与 spec_has_content 判据承担（返回 True）；终态 spec
            # 无论有无 verification-report.md 均在本分支短路、到不了下方分类
            # 分支（该分类分支仅服务非终态），出现在派发队列本身属异常，由
            # 派发层状态机语义管辖（非法 transition 被拒），不由本闸门越权代管。
            self._pm.logger.debug(
                "pm_engine",
                f"内容完整性闸门终态豁免：'{spec_name}' status={status}，"
                f"目录无认可内容但不冻结不告警（已交付/归档 spec）",
            )
            return False

        if self._has_delivered_report(spec_name):
            return self._handle_delivered_no_content(spec_name)

        # fix-blocked-freeze-classification 3.1：收敛到 freeze_for_human 单一
        # 入口（frozen + 人工升级告警成对写入），消除「各站点各自记得成对」
        # 的漂移面。error 文案原样保留（长文案，不强制统一前缀）。
        self._pm.state_machine.freeze_for_human(
            spec_name,
            error=(
                f"SPEC 内容缺失：spec/changes/{spec_name}/ 目录不含 "
                f"proposal.md/design.md/tasks.md/specs/**/*.md 任一实质内容，"
                f"已中止派发并冻结，需人工补全 spec 内容后解冻"
            ),
            signal_type="spec_content_missing",
            severity="major",
            description=(
                f"'{spec_name}' 的 spec/changes/{spec_name}/ 目录为空或无实质"
                f"内容，已中止派发并冻结等待人工处置"
            ),
            evidence=(
                f"spec={spec_name}; 判定=spec_has_content False；"
                f"缺失文件=proposal.md/design.md/tasks.md/specs/**/*.md 全缺"
            ),
            recommended_action=(
                "补全 spec/changes/<spec_name>/ 内容（proposal.md/design.md/"
                "tasks.md/specs/*.md 任一即可）后解冻 spec；补内容后该告警将"
                "被自动闭环（spec_content_missing → spec_terminal_or_unblocked）"
            ),
            alert_callback=self._pm._send_human_escalation_alert,
        )
        self._pm.logger.error(
            "pm_engine",
            f"内容完整性闸门命中：'{spec_name}' 空 spec，冻结为 blocked",
        )
        return True

    def _has_delivered_report(self, spec_name: str) -> bool:
        """spec 目录是否存在验证链落盘的 verification-report.md（分类凭据）。"""
        if not _is_safe_spec_name(spec_name):
            # 同 spec_has_content（bf17492bd055）：非法名不拼路径，保守按
            # 「无凭据」走既有冻结路径（与下方 OSError 分支同一缺省方向）
            _logger.warning(
                "spec 名含非法路径成分，按无验证报告保守处理: %r",
                spec_name,
            )
            return False
        try:
            return (
                Path(self._pm.project_root)
                / "spec"
                / "changes"
                / spec_name
                / _DELIVERED_REPORT_FILENAME
            ).is_file()
        # [fenix-ignore:73c76dafba33] 非死代码：is_file 仅吞 ENOENT/ENOTDIR/EBADF/ELOOP，EACCES/EIO 等其余 OSError 仍向外抛出，本分支可达
        except OSError:
            return False  # 探测异常按「无凭据」走既有冻结路径（保守分类）

    def _handle_delivered_no_content(self, spec_name: str) -> bool:
        """「已交付未落盘」分类（alert-noise-governance 1.2，design D2）。

        目录无认可内容但存在 verification-report.md——已交付 spec 被外部
        STATE 重置，或废弃半成品。不冻结（处置方向与「空 spec」相反：冻结
        会把待裁决 spec 封进 blocked，人工裁决上下文即丢失），改产独立信号
        ``spec_delivered_no_content`` 引导裁决：补 tasks.md 归档凭据，或明确
        废弃后置终态。派发仍被拦（返回 True，spec_has_content 判据不动），
        最坏多一条待裁决告警、无预算损失路径。

        幂等短路（MUST）：本分支放弃冻结即失去「status==blocked → 下次短路」
        的既有幂等保护，而 SPEC 状态停在 ready 会被恢复精触发（60s）与
        full_scan 反复命中——已存在同 spec 同 signal_type 未处理告警时不再
        追加（对齐 admin_monitor._throttled 的「已存在未处理升级告警」判据），
        否则每分钟追加一条 major 告警。
        """
        try:
            from core.admin_store import AdminStore

            store = AdminStore(self._pm.project_root, self._pm.logger)
            if store.unhandled_for(spec_name, SPEC_DELIVERED_NO_CONTENT_SIGNAL) is not None:
                # 幂等命中：告警在案待裁决，仅保持派发拦截；重复命中日志降
                # debug（恢复精触发 60s 一轮，info 级即刷屏）
                self._pm.logger.debug(
                    "pm_engine",
                    f"内容完整性闸门重复命中（spec_delivered_no_content 告警"
                    f"在案）：'{spec_name}' 保持派发拦截，不重复告警",
                )
                return True
        except Exception as e:
            # 幂等预检失败不阻断告警写入（宁多一条不漏告警）；写入侧
            # _send_human_escalation_alert 自带 try/except 容错
            self._pm.logger.warning(
                "pm_engine",
                f"spec_delivered_no_content 幂等预检失败 '{spec_name}': {e}",
            )

        self._pm.logger.warning(
            "pm_engine",
            f"内容完整性闸门命中（已交付未落盘）：'{spec_name}' 仅存 "
            f"verification-report.md、无认可内容，产 spec_delivered_no_content"
            f"待人工裁决（不冻结）",
        )
        # 经统一告警入口写入（trigger 由 alert_lifecycle.build_trigger 按
        # signal_type 推导为 spec_delivered_adjudicated，调用点无需显式传）
        self._pm._send_human_escalation_alert(
            spec_name=spec_name,
            signal_type=SPEC_DELIVERED_NO_CONTENT_SIGNAL,
            severity="major",
            description=(
                f"'{spec_name}' 的 spec/changes/{spec_name}/ 目录仅存 "
                f"verification-report.md、无认可内容（proposal.md/design.md/"
                f"tasks.md/specs/**/*.md 全缺）——疑似已交付 spec 被外部重置"
                f"或废弃半成品。未冻结，等待人工裁决"
            ),
            evidence=(
                f"spec={spec_name}; 判定=spec_has_content False 且 "
                f"{_DELIVERED_REPORT_FILENAME} 在场；处置=不冻结、产独立信号"
                f"引导裁决（区别于 spec_content_missing 的冻结路径）"
            ),
            recommended_action=(
                "二选一裁决：① 按已交付认定补 tasks.md 归档凭据（或写处置记"
                "录说明预期空 spec）后人工 handled 收口；② 确认废弃则将 spec "
                "置终态（done/archived），本告警经 spec_delivered_adjudicated "
                "条件自动闭环。裁决前派发持续被拦，不会盲目重实现"
            ),
        )
        return True

    # ── 存量幽灵条目结构性清退（fix-legacy-ghost-spec-entry-reclaim）──

    def _spec_has_active_worktree(self, spec_name: str) -> bool:
        """归属 worktree 是否仍活跃（框架锚定豁免探测，code-review 216a09577e1a）。

        ``has_active_worktree`` 用 ``is True`` 严格判定（对齐 recovery.py D1
        ``has_pending_merge`` 的 mock 替身回归先例）：既有夹具的
        ``agent_runner`` 为 MagicMock（``bool(MagicMock()) is True``），裸真值
        判定会把替身误判为「worktree 活跃」而豁免全部候选、令指纹判定整体
        失效；生产实现（worktree_manager.lifecycle）恒返回真实 bool。

        Returns:
            True = 仍有活跃 worktree（条目仍被框架锚定，豁免清退）；
            探测链任一环节缺失/异常按 False 保守处置（implementer_run/branch
            锚点字段豁免仍兜底，不阻断本轮对账）。
        """
        try:
            wm = getattr(
                getattr(self._pm, "agent_runner", None),
                "worktree_manager",
                None,
            )
            if wm is not None and wm.has_active_worktree(spec_name) is True:
                return True
        except Exception:
            pass
        return False

    def detect_ghost_entries(self, now=None) -> dict:
        """幽灵指纹判定（design D2 三条件 AND，零误杀取向）。

        对 STATE 全部条目逐条判定，任何一条不成立 → 不命中（维持既有链路，
        零日志噪音）：

        0. 非法路径成分 spec 名（``_is_safe_spec_name`` 拒绝，与
           spec_has_content 同谓词保守语义）：不进命中清单、另入跳过清单待
           告警（task 1.1）；
        1. 终态豁免：终态条目（权威口径复用 alert_lifecycle 终态常量，含
           design D2 字面的 ``pushed``——状态机唯一终态）不参与判定；
        2. ``spec_has_content(project_root, name)`` 为 True 不命中：物化过
           最小 proposal 的条目（7f7ee45e2 范式）恒为 True，天然不命中；
        3. 新鲜度豁免：created 距今不足
           ``GHOST_ENTRY_FRESHNESS_MINUTES``（30 分钟）不命中；created 缺失
           或不可解析（判龄失败）保守视为未过窗、不清退；
        4. 框架锚定豁免（code-review 216a09577e1a）：``implementer_run`` /
           ``branch`` 锚点非空、或归属 worktree 仍活跃
           （``_spec_has_active_worktree``）的条目不参与判定、入 skipped
           留痕——「无内容 + 零提交 + 超窗」对在途实施中的 spec 同样可能
           成立（旧数据或绕过内容闸门的外部写入流程 + 目录被清空），结构性
           清退会孤儿化在飞 run 并丢失 STATE 锚点；
        5. ``git_path_has_commits`` 为 True（git 全历史有提交）不命中；
           git 探测受单轮总量预算约束（``_GHOST_GIT_PROBE_BUDGET_S``，
           code-review f07703eed1e6）：累计耗时超预算后剩余候选本轮跳过
           （保守不清退，下轮对账继续），避免候选多且 git 异常时单轮对账
           耗时无上界；预算耗尽未对账的候选入 ``budget_skipped`` 子清单
           （code-review 3d38467a630a：经返回结构与聚合告警文案透出，使
           「本轮对账不完整」在告警/返回值层面可见，不再仅一条 info 日志
           可追溯）；
        6. 冻结豁免（code-review f58f32025420）：``status == blocked`` 或
           ``frozen`` 标记在位的条目豁免清退、入 skipped 留痕（子清单
           ``frozen_hold`` 单列供告警侧标注「已冻结待人工」）——内容闸门
           （check_spec_content_missing → freeze_for_human，status=blocked
           + frozen=True 成对落盘）冻结的空目录条目恰是「空目录 + 零 git
           提交 + 无锚定」形态，结构性清退会架空冻结语义「唯一出路是人工
           解冻」，并令在案 spec_content_missing 告警指向已删除的 spec
           （人工按告警引导补内容时条目已消失）。零 IO 判定置于 git 子进程
           探测之前（同锚定豁免的预算节约考虑）。

        三条件（2∧3∧5）同时成立且未触发 1/4/6 豁免才判幽灵——与幽灵定义
        （「从未物化立项」）重合，误杀前提收敛为「目录从未存在且从未提交
        且注册已超 30 分钟、已不被框架锚定且未被冻结待人工」。

        Returns:
            ``{"hits": [...], "skipped": [...], "anchored": [...],
            "frozen_hold": [...], "budget_skipped": [...]}``：hits 每项含
            spec 名、命中时状态与三项指纹证据（created/age、目录探测、
            git log 空输出）；skipped 为保守跳过名清单（非法路径成分待人工
            + 框架锚定豁免 + 冻结豁免，不清退），anchored / frozen_hold
            子清单分别单列框架锚定与冻结豁免成员（供告警侧区分措辞并豁免
            升级），budget_skipped 为本轮因 git 探测预算耗尽未对账的候选
            名清单（保守不清退，下轮对账继续）。
        """
        if now is None:
            now = datetime.now(timezone.utc)
        elif now.tzinfo is None:
            # naive now 与 aware created 直接相减抛 TypeError、从逐条循环
            # 冒出致整轮幽灵清退失败——与 entry_age_minutes 对 created 的
            # 归一口径同策略（调用方误传 datetime.now() 形态时入口收口）。
            now = now.astimezone()
        hits: list = []
        skipped: list = []
        anchored: list = []
        frozen_hold: list = []
        budget_skipped: list = []
        git_probe_spent_s = 0.0
        git_probe_over_budget = False
        # 冻结豁免判据同源引用（f58f32025420）：FROZEN_FIELD/SpecStatus 权威
        # 常量复用，不手抄字面量（对齐上方 alert_lifecycle 终态常量先例）
        from core.state_machine import FROZEN_FIELD, SpecStatus
        # [fenix-ignore:e55afea2a5a6] read_one 经 read_all → _normalize_entries 已过滤非 dict 条目（core/state_machine.py read_all 防御层），read_all 同源；entry.get 不会抛 AttributeError（非 dict 再防御同 check_blockers 先例）
        all_specs = self._pm.state_machine.read_all() or {}
        # 终态口径复用 alert_lifecycle 权威常量（done/pushed + spec 文本
        # archived 向前兼容拼写），不手抄副本——与 check_spec_content_missing
        # 同源引用，权威集合扩容时自动跟随。
        from core.alert_lifecycle import (
            DELIVERED_ADJUDICATED_TERMINAL_STATUSES as _TERMINAL,
        )

        for name, entry in all_specs.items():
            if not isinstance(entry, dict):
                continue
            if not _is_safe_spec_name(name):
                # 非法路径成分（``..``/分隔符/隐藏名）：保守跳过不清退，
                # 只入跳过清单待人工告警（design D3 / spec Requirement 2）
                skipped.append(name)
                continue
            status = entry.get("status")
            if status in _TERMINAL:
                # 终态豁免（design D2：终态 pushed 豁免）
                continue
            if spec_has_content(self._pm.project_root, name):
                # 条件 1 不成立：有实质内容，静默跳过（零日志噪音）
                continue
            age = entry_age_minutes(entry, now)
            if age is None or age < GHOST_ENTRY_FRESHNESS_MINUTES:
                # 条件 3 不成立：新条目豁免 / 判龄失败保守不清退
                continue
            # 条件 6 冻结豁免（f58f32025420）：blocked / frozen=True 条目待
            # 人工处置，不可被结构性清退（冻结语义唯一出路是人工解冻）；
            # 入 skipped 留痕、frozen_hold 子清单单列（告警侧标注「已冻结
            # 待人工」并与非法名条目的升级口径区分）。判定置于条件 4 框架
            # 锚定豁免之前（49cc796374e2）：与 reclaim 锁内复核谓词
            # _removal_allowed（终态→冻结→锚定）同序，保证「既冻结又锚定」
            # 条目一致归入 frozen_hold、按冻结通道措辞告警，不被锚定分支
            # 抢先归入 anchored 误标「在途正常形态」。
            if status == SpecStatus.BLOCKED or bool(entry.get(FROZEN_FIELD)):
                skipped.append(name)
                frozen_hold.append(name)
                continue
            # 条件 4 框架锚定豁免（216a09577e1a）：锚点判定零 IO，置于 git
            # 子进程探测之前——命中即免一次 ``git log --all``（同步节约
            # f07703eed1e6 的探测预算）。可空字段解析（StateParser nullable
            # 归一清单）保证 implementer_run/branch 读回 None 或真实值，
            # ``str(x or "")`` 口径对齐 budget 锚点读取先例。（冻结豁免已
            # 先行分流，本分支只承接未冻结的锚定条目）
            if (
                str(entry.get("implementer_run") or "").strip()
                or str(entry.get("branch") or "").strip()
                or self._spec_has_active_worktree(name)
            ):
                # 仍被派发链路锚定（在途实施中属正常形态）：不清退，入既有
                # skipped 留痕清单；仅框架锚定豁免不升级人工（见
                # _send_ghost_reclaim_alert 的 anchored 区分）
                skipped.append(name)
                anchored.append(name)
                continue
            if git_probe_over_budget:
                # 条件 5 预算已耗尽：剩余候选本轮跳过探测、保守不清退，下轮
                # 对账继续（耗尽日志在越过阈值时记一次，见下）；候选名入
                # budget_skipped 子清单（3d38467a630a：经返回结构与聚合告警
                # 文案透出本轮对账不完整，不再仅 info 日志可追溯）
                budget_skipped.append(name)
                continue
            _probe_started = time.monotonic()
            has_commits = git_path_has_commits(self._pm.project_root, name)
            git_probe_spent_s += time.monotonic() - _probe_started
            if git_probe_spent_s > _GHOST_GIT_PROBE_BUDGET_S:
                git_probe_over_budget = True
                self._pm.logger.info(
                    "pm_engine",
                    f"幽灵对账 git 探测累计耗时 {git_probe_spent_s:.1f}s 超预算 "
                    f"{_GHOST_GIT_PROBE_BUDGET_S:.0f}s，本轮剩余候选跳过探测"
                    f"（保守不清退，下轮对账继续）",
                )
            if has_commits:
                # 条件 5 不成立：git 全历史有提交（曾立项，目录可能被误删）
                continue
            hits.append(
                {
                    "spec": name,
                    "status": status,
                    "created": str(entry.get("created") or ""),
                    "age_minutes": round(age, 1),
                    "dir_evidence": (
                        f"spec/changes/{name}/ 无实质内容"
                        "（proposal.md/design.md/tasks.md/specs/**/*.md 全缺）"
                    ),
                    "git_evidence": (
                        f"git -C {self._pm.project_root} log --all -- "
                        f"spec/changes/{name} 输出为空（全历史零提交）"
                    ),
                }
            )
        return {
            "hits": hits,
            "skipped": skipped,
            "anchored": anchored,
            "frozen_hold": frozen_hold,
            "budget_skipped": budget_skipped,
        }

    def reclaim_ghost_entries(self) -> dict:
        """幽灵条目对账清退入口（design D3/D4：先收集全部命中再批量执行）。

        配置开关 ``gates.ghost_entry_reclaim``（默认 on，task 2.2）关闭时
        直接返回零副作用。单轮至多一条聚合告警列出全部清退/跳过条目
        （替代逐条 freeze→escalate 的人工通道）；防重对齐
        ``_handle_delivered_no_content`` 的未处理告警先例（本文件
        spec_delivered_no_content 分支——同指纹未处理告警在场时不重复告警）。

        Returns:
            ``{"enabled", "reclaimed", "skipped", "alerted", "frozen_hold",
            "budget_skipped"}``；reclaimed 为实际完成 remove_spec + 台账
            留痕的命中清单；frozen_hold 为冻结豁免子清单（f58f32025420，
            告警侧标注「已冻结待人工」不清退）；budget_skipped 为本轮因
            git 探测预算耗尽未对账的候选名清单（3d38467a630a）；两键均为
            增补键，既有键形态不变。
        """
        if not self._pm._get_config("gates.ghost_entry_reclaim", True):
            # 开关 off：对账入口直接返回（design D4），零判定零副作用
            return {
                "enabled": False,
                "reclaimed": [],
                "skipped": [],
                "alerted": False,
                "frozen_hold": [],
                "budget_skipped": [],
            }

        verdict = self.detect_ghost_entries()
        hits = verdict["hits"]
        skipped = verdict["skipped"]
        # 框架锚定豁免子清单（216a09577e1a）：skipped 成员，告警侧据此区分
        # 措辞且仅锚定豁免的轮次不升级人工
        anchored = verdict.get("anchored") or []
        # 冻结豁免子清单（f58f32025420）与预算耗尽未对账清单（3d38467a630a）：
        # 透出至返回结构与聚合告警文案（增键不改既有键）
        frozen_hold = verdict.get("frozen_hold") or []
        budget_skipped = verdict.get("budget_skipped") or []
        if not hits and not skipped:
            if budget_skipped:
                # 预算耗尽未对账清单非空的空转轮（code-review 89283fed0701，
                # 对齐 3d38467a630a「对账不完整须可见」）：本分支不调用
                # _send_ghost_reclaim_alert，聚合告警的 budget_note 通道不可
                # 达，warning 留痕补可见性（越过预算阈值那一刻仅一条 info，
                # 不足以承载「本轮对账不完整」）；真零命中空转仍零日志噪音
                self._pm.logger.warning(
                    "pm_engine",
                    f"幽灵对账本轮零命中但 {len(budget_skipped)} 条候选因 git "
                    f"探测预算耗尽未对账（本轮对账不完整，保守不清退，下轮对"
                    f"账继续）：{','.join(str(s) for s in budget_skipped)}",
                )
            # 零命中：幂等空转（零副作用、零日志噪音——design D4）
            return {
                "enabled": True,
                "reclaimed": [],
                "skipped": [],
                "alerted": False,
                "frozen_hold": [],
                "budget_skipped": budget_skipped,
            }

        reclaimed: list = []
        # 锁内豁免复核谓词（code-review item 4a307fb1c617）：快照判定与
        # 删除之间并发写者把条目置终态/冻结/锚定的翻转，在 .STATE.md.lock
        # 临界区内以删除时刻最新 entry 二次复核（remove_spec_if，与 CAS
        # 条件写同范式），豁免判据与 detect_ghost_entries 终态豁免/条件 4
        # 框架锚定/条件 6 冻结豁免同源。内容复核亦入谓词（code-review
        # 6ef9a6926698）：spec_has_content 仅数次 is_file/rglob 目录探测，
        # 轻量到可入持锁窗口，拦得住窗口内并发物化刚写入的实质内容（30
        # 分钟新鲜度豁免只护新注册条目）；worktree 探测链路较重（经
        # agent_runner 替身），仍不入持锁谓词、沿用快照侧判定。
        from core.state_machine import FROZEN_FIELD, SpecStatus
        from core.alert_lifecycle import (
            DELIVERED_ADJUDICATED_TERMINAL_STATUSES as _TERMINAL,
        )

        for hit in hits:
            name = hit["spec"]
            # 谓词按 hit 现场构造、复核目标经默认参数显式绑进签名
            # （code-review 762026b31f78）：「复核目标=被删条目」由签名
            # ``_name=name`` 承载，不靠闭包隐式引用外层循环变量——那层对应
            # 关系纯靠调用时序维持，remove_spec_if 未来改为重试/批量调用
            # 或循环重排时闭包形态会静默探测错误 spec 且无编译期信号；
            # 默认参数形态下误提到循环外定义则直接 NameError 显性失败。

            def _removal_allowed(entry, _name=name):
                """返回 True = 允许删除（remove_spec_if 谓词契约：False 即拒绝删除）。

                豁免命中（终态/blocked/冻结/框架锚定）返回 False 拒绝删除，
                未豁免返回 True 放行删除；``_name`` 为被删条目名（默认参数
                绑定本 hit），内容复核只探测它。
                """
                status = entry.get("status")
                if status in _TERMINAL:
                    return False
                if status == SpecStatus.BLOCKED or bool(entry.get(FROZEN_FIELD)):
                    return False
                if (
                    str(entry.get("implementer_run") or "").strip()
                    or str(entry.get("branch") or "").strip()
                ):
                    return False
                # 锁内内容复核（code-review 6ef9a6926698）：物化流程不受
                # .STATE.md.lock 约束，快照判定（detect_ghost_entries 条件 1）
                # 与本删除之间的窗口内刚写入 proposal/tasks 等实质内容的条目
                # 不该被清退——删除前以 spec_has_content 重查一次（零误杀取向，
                # 谓词内不记日志：reject 已由 remove_spec_if 的 warning 承载）；
                # 复核自身异常保守不删，且不把异常冒泡进 _mutate_locked 临界区。
                try:
                    if spec_has_content(self._pm.project_root, _name):
                        return False
                except Exception:
                    return False
                return True

            if not self._pm.state_machine.remove_spec_if(name, _removal_allowed):
                # 竞争消失（他写者已移除）或锁内复核命中豁免（窗口内被并发
                # 冻结/终态/锚定）：不算本轮清退，不留痕——下一轮对账按
                # 最新快照归类（冻结豁免入 frozen_hold 待人工）
                continue
            reclaimed.append(hit)
            self._append_ghost_reclaim_ledger(name, hit)

        alerted = self._send_ghost_reclaim_alert(
            reclaimed,
            skipped,
            anchored,
            frozen_hold=frozen_hold,
            budget_skipped=budget_skipped,
        )
        return {
            "enabled": True,
            "reclaimed": reclaimed,
            "skipped": skipped,
            "alerted": alerted,
            "frozen_hold": frozen_hold,
            "budget_skipped": budget_skipped,
        }

    def _append_ghost_reclaim_ledger(self, name: str, hit: dict) -> None:
        """逐条台账留痕（design D3）：kind=ghost-entry-reclaimed + 三项证据。

        append-only jsonl（对齐 maintenance_ledger 的 ``append_run_line``
        原子追加约定）；写入失败不阻断清退主流程（留痕尽力，宁清退不回滚
        ——移除本身已原子完成，台账失败仅记 WARNING）。
        """
        from core.agent_runner.run_files import append_run_line
        from core.timelib import now_utc, to_storage

        record = {
            "ts": to_storage(now_utc()),
            "kind": GHOST_RECLAIM_LEDGER_KIND,
            "spec": name,
            "status_at_reclaim": hit.get("status"),
            "evidence": {
                "created": hit.get("created"),
                "age_minutes": hit.get("age_minutes"),
                "dir_probe": hit.get("dir_evidence"),
                "git_log": hit.get("git_evidence"),
            },
        }
        try:
            path = ghost_reclaim_ledger_path(self._pm.project_root)
            path.parent.mkdir(parents=True, exist_ok=True)
            append_run_line(path, record)
        except OSError as e:
            self._pm.logger.warning(
                "pm_engine",
                f"幽灵清退台账写入失败（清退已生效，留痕缺失）'{name}': {e}",
            )

    def _send_ghost_reclaim_alert(
        self,
        reclaimed: list,
        skipped: list,
        anchored=(),
        frozen_hold=(),
        budget_skipped=(),
    ) -> bool:
        """单条聚合告警（design D3）：列出本轮全部清退/跳过条目与证据。

        防重（幂等）：存在任一同 signal_type 未处理升级告警时不再追加
        （对齐 _handle_delivered_no_content 的 ``unhandled_for`` 先例），
        否则每轮 full_scan（30 分钟周期）重复追加 major 告警。配套地，本
        告警以 ``spec=None`` 哨兵落盘（daemon 级清单型告警无单一归属 spec，
        清单完整保留在 description/evidence）——``unhandled_for(None, …)``
        预查只匹配 spec=None 记录，写非 None spec 会使幂等防重永不生效
        （对齐 admin_monitor restart_failed 先例）。

        ``anchored``（216a09577e1a）：skipped 中框架锚定豁免条目的子清单，
        渲染措辞与非法名条目区分；仅锚定豁免（无清退、无非法名）的轮次属
        在途正常形态，只 debug 留痕不升级人工（防告警噪音）。

        ``frozen_hold``（f58f32025420）：skipped 中冻结豁免条目的子清单，
        渲染措辞单列「已冻结待人工」（处置走冻结通道，不并入非法名升级）；
        ``budget_skipped``（3d38467a630a）：本轮因 git 探测预算耗尽未对账
        的候选名清单，仅在告警文案附计数说明（候选保守不清退，下轮对账
        继续）。
        """
        anchored_set = set(anchored)
        frozen_set = set(frozen_hold)
        # 需要人工介入的跳过条目 = 非法路径成分名（锚定豁免名 + 冻结豁免名
        # 排除在外：冻结条目的处置由冻结通道接管，不并入本告警升级口径）
        alertable_skipped = [
            s
            for s in skipped
            if s not in anchored_set and s not in frozen_set
        ]
        if not reclaimed and not alertable_skipped:
            if skipped:
                # 仅豁免类跳过（框架锚定属在途正常形态、冻结豁免走冻结处置
                # 通道）：debug 留痕即止，不发零清退 major 告警
                self._pm.logger.debug(
                    "pm_engine",
                    f"幽灵对账本轮无清退，仅 {len(skipped)} 条豁免跳过"
                    f"（框架锚定 {len(anchored_set)} 条 / 已冻结待人工 "
                    f"{len(frozen_set)} 条，不升级）："
                    f"{','.join(str(s) for s in skipped)}",
                )
            if budget_skipped:
                self._pm.logger.debug(
                    "pm_engine",
                    f"幽灵对账本轮另有 {len(budget_skipped)} 条候选因 git "
                    f"探测预算耗尽未对账（保守不清退，下轮对账继续）："
                    f"{','.join(str(s) for s in budget_skipped)}",
                )
            # 竞态空转（code-review item 9d66dd115abd）：检出后条目被并发
            # 写者全部移除，零副作用零清单——不发零条目 major 告警
            return False
        names = (
            [h["spec"] for h in reclaimed] + [str(s) for s in alertable_skipped]
        )
        spec_ref = names[0] if len(names) == 1 else ",".join(names)
        try:
            from core.admin_store import AdminStore

            store = AdminStore(self._pm.project_root, self._pm.logger)
            if store.unhandled_for(None, GHOST_RECLAIM_SIGNAL_TYPE) is not None:
                # 幂等命中：聚合告警在案待人工，不重复追加同内容聚合告警；
                # 但本轮增量（新清退/新跳过条目）须并入在案告警可见面
                # （2e4a1e8615e9）——在案清单是上一轮快照，新清退只进台账
                # 不进任何告警面时，人工按在案清单核对会漏看后续被删条目
                delta_appended = self._append_ghost_reclaim_delta(
                    store, reclaimed, alertable_skipped, budget_skipped
                )
                self._pm.logger.debug(
                    "pm_engine",
                    "幽灵条目聚合告警在案，本轮不重复告警"
                    f"（清退 {len(reclaimed)} 条 / 跳过 {len(alertable_skipped)} 条）"
                    + ("，本轮增量已并入在案告警清单" if delta_appended else ""),
                )
                return False
        except Exception as e:
            # 幂等预检失败不阻断告警写入（宁多一条不漏告警）
            self._pm.logger.warning(
                "pm_engine",
                f"幽灵清退告警幂等预检失败（继续写入）: {e}",
            )

        lines = []
        for hit in reclaimed:
            lines.append(
                f"- {hit['spec']}（status={hit.get('status')}）：已 remove_spec "
                f"清退；created={hit.get('created')}（距今 "
                f"{hit.get('age_minutes')} 分钟）；{hit.get('dir_evidence')}；"
                f"{hit.get('git_evidence')}"
            )
        for name in skipped:
            if name in anchored_set:
                lines.append(
                    f"- {name}：仍被框架锚定（implementer_run/branch 锚点或"
                    f"活跃 worktree 在场，在途实施中），本轮不清退（正常形态，"
                    f"无需人工处置）"
                )
            elif name in frozen_set:
                lines.append(
                    f"- {name}：已被冻结待人工（status=blocked / frozen 标记"
                    f"在位，冻结处置通道接管），本轮豁免清退"
                )
            else:
                lines.append(f"- {name}{_ILLEGAL_NAME_SKIP_LINE_SUFFIX}")
        detail = "\n".join(lines)
        anchored_note = (
            f"；另 {len(anchored_set)} 条框架锚定条目豁免清退（在途正常形态）"
            if anchored_set
            else ""
        )
        frozen_note = (
            f"；另 {len(frozen_set)} 条已冻结待人工条目豁免清退（冻结处置"
            f"通道接管）"
            if frozen_set
            else ""
        )
        budget_note = (
            f"；本轮另有 {len(budget_skipped)} 条候选因 git 探测预算耗尽未"
            f"对账（下轮对账继续）"
            if budget_skipped
            else ""
        )
        self._pm.logger.warning(
            "pm_engine",
            f"幽灵条目对账清退：{len(reclaimed)} 条清退 / "
            f"{len(alertable_skipped)} 条跳过待人工（{spec_ref}）",
        )
        # code-review item ff509339a250：spec 哨兵写 None——unhandled_for
        # (None, …) 幂等预查只匹配 spec=None 记录，写非 None 的 spec_ref
        # 会使防重永不生效、每轮 full_scan 重复追加（对齐 admin_monitor
        # restart_failed 先例）；清单完整进 description/evidence。
        self._pm._send_human_escalation_alert(
            spec_name=None,
            signal_type=GHOST_RECLAIM_SIGNAL_TYPE,
            severity="major",
            description=(
                f"幽灵条目对账清退：本轮结构性移除 {len(reclaimed)} 条「从未"
                f"立项」的裸注册条目（remove_spec + 台账留痕，替代逐条 "
                f"freeze→escalate），另有 {len(alertable_skipped)} 条非法名条目"
                f"保守跳过待人工{anchored_note}{frozen_note}{budget_note}。"
                f"清单：\n{detail}"
            ),
            evidence=(
                f"指纹=三条件 AND（spec_has_content False + git 全历史零提交"
                f"+ 注册超 {GHOST_ENTRY_FRESHNESS_MINUTES} 分钟，且不被框架"
                f"锚定）；台账=.fenix/{GHOST_RECLAIM_LEDGER_FILENAME}；明细："
                f"\n{detail}"
            ),
            recommended_action=(
                "核对清单证据确认清退无误后人工 handled 收口；如需保留某条目"
                "（如手工误判），物化 spec/changes/<name>/ 实质内容后正常重"
                "立项即可，本告警不自动闭环"
            ),
        )
        return True

    def _append_ghost_reclaim_delta(
        self, store, reclaimed: list, alertable_skipped: list, budget_skipped=()
    ) -> bool:
        """幂等命中期把本轮增量并入在案聚合告警（code-review 2e4a1e8615e9）。

        在案聚合告警的清单是上一轮快照：其后各轮的新清退条目只进台账、不进
        任何告警面，人工按在案清单核对「清退无误」时会漏看后续被删条目。经
        公开批量改写入口 ``update_records``（单次排他锁内读-改-写）把本轮
        增量以「本轮增量」小节追加到在案告警的 description/evidence，保证
        告警关闭前清单与实际清退集一致；幂等语义不变（不重复发同内容聚合
        告警，增量只并入既有在案告警）。非法路径成分名条目永不清退、每轮
        原样进入跳过清单（code-review item 905b7836854c）：并入前解析在案
        告警已列出的非法名条目，仅并入真正新增条目，否则内容相同的同一块
        会逐轮重复追加致告警字段无界增长、「新发生」措辞失真。记录已被
        并发 handled / 拒写时不阻断主流程——增量仍由台账留痕兜底。预算
        耗尽注记（cf4a0949cc71）同理随新增条目块走：其计数 N 随候选集
        逐轮波动，零新增轮次单独成块会因整体去重恒失配而逐轮重复并入。

        Returns:
            True = 增量已并入在案告警；False = 无增量或未并入（并发 handled
            / 拒写，按台账兜底处理）。
        """
        if not reclaimed and not alertable_skipped and not budget_skipped:
            return False
        pending = store.unhandled_for(None, GHOST_RECLAIM_SIGNAL_TYPE)
        if pending is None:
            # 在案告警刚被并发 handled：无并入目标，增量按台账兜底
            return False
        # 幂等去重（code-review item 905b7836854c）：非法路径成分名条目永不
        # 清退、每轮原样进入 alertable_skipped，不去重会把内容相同的「本轮
        # 增量」块逐轮重复并入在案告警（description/evidence 无界增长）。
        # 解析在案告警已列出的非法名条目（原清单与增量行写点措辞均由
        # _ILLEGAL_NAME_SKIP_LINE_SUFFIX 单源派生、逐字一致：行首「- 」+
        # 行尾固定后缀精确提取，名字含「：」亦稳健），仅并入真正新增条目；
        # 已清退条目已 remove_spec、不会复发，不做去重——再次命中属真实
        # 新事件，须进告警可见面。
        illegal_line_suffix = _ILLEGAL_NAME_SKIP_LINE_SUFFIX
        merged_illegal_set: set = set()
        for field in ("description", "evidence"):
            for line in str(pending.get(field) or "").splitlines():
                stripped = line.strip()
                if not stripped.startswith("- "):
                    continue
                if not stripped.endswith(illegal_line_suffix):
                    continue
                name = stripped[2 : -len(illegal_line_suffix)].strip()
                if name:
                    merged_illegal_set.add(name)
        new_skipped = [
            s for s in alertable_skipped if str(s) not in merged_illegal_set
        ]
        if not reclaimed and not new_skipped:
            # 本轮零新增（仅既有非法名条目原样复发）：零改写，同时免去
            # store 全量读改写。预算耗尽注记（cf4a0949cc71）随新增条目块
            # 走、不单独追加：其计数 N = len(budget_skipped) 随候选集逐轮
            # 波动，单独成块时「delta_text 整体出现在在案 description」
            # 去重恒失配，会逐轮重复并入致 description/evidence 无界增长
            # （同 905b7836854c 形态）；预算候选保守不清退、下轮对账继续，
            # 不并入告警可见面无信息损失（本轮仍由台账/日志留痕）。
            return False
        delta_lines = [
            f"- {hit['spec']}（status={hit.get('status')}）：已 remove_spec "
            f"清退；created={hit.get('created')}（距今 "
            f"{hit.get('age_minutes')} 分钟）"
            for hit in reclaimed
        ]
        delta_lines.extend(
            f"- {name}{_ILLEGAL_NAME_SKIP_LINE_SUFFIX}" for name in new_skipped
        )
        delta_text = "本轮增量（在案告警发出后新发生，与上方清单合并核对）："
        # 预算注记仅随新增条目块拼装（上方零新增门已保证此处必有块）：
        # N 随候选集逐轮波动，绝不单独成块触发逐轮重复并入（cf4a0949cc71）
        if budget_skipped:
            delta_text += (
                f"另有 {len(budget_skipped)} 条候选因 git 探测预算耗尽本轮"
                f"未对账（下轮对账继续）。"
            )
        if delta_lines:
            delta_text += "\n" + "\n".join(delta_lines)
        if delta_text in str(pending.get("description") or ""):
            # 同一增量块已在案（防御性兜底：正常路径下新条目并入后下轮即被
            # 非法名解析去重/清退不复发，不应再有逐字同块）：不重复并入
            return False
        alert_id = pending.get("id")

        merged = False

        def _merge_delta(records: list) -> bool:
            nonlocal merged
            for rec in records:
                if rec.get("id") != alert_id or rec.get("handled"):
                    continue
                for field in ("description", "evidence"):
                    base = str(rec.get(field) or "")
                    rec[field] = base + ("\n" if base else "") + delta_text
                merged = True
                return True
            return False

        written = store.update_records(_merge_delta)
        if written is None:
            self._pm.logger.warning(
                "pm_engine",
                "幽灵清退本轮增量并入在案告警失败（记录拒写，增量以台账留痕兜底）",
            )
            return False
        if not merged:
            # update_records 正常写回但 fn 未命中合并目标：在案告警在
            # unhandled_for 预查与本次改写之间被并发 handled——无并入目标，
            # 增量按台账兜底（code-review item 86bf021ed02a：update_records
            # 契约是正常写回返回 fn 结果，False≠拒写，成功判据必须取
            # _merge_delta 的实际命中结果而非 written 真值）
            return False
        return True
