"""fastlane.py — bug-found 小缺陷轻量通道（add-pipeline-throughput-governance 4.x）。

三条件判定（minor-defect-fastlane spec，design D4）：

  ① 本轮失败场景数 = 1；
  ② judge 归因的修复影响面 ≤ 3 文件（从 ``judge_attribution.json`` 的
     attribution 摘要提取仓库相对路径；清单不可读按「不满足」保守回落整轮
     ——与条件③的 fail-open 方向相反：fastlane 是优化通道，证据缺失宁可
     整轮也不误入）；
  ③ 无 judge 争议/裁决标记——判据从 judge/实现/验证结果文件
     ``.fenix-run-result.json``
     的 findings 中 dispute/adjudication 类条目读取（读取先例
     ``branch_guard._disputed_deliverables`` 对 ``deliverable-dispute`` 的解析）；
     信号机制缺失或无条目时按「无争议」fail-open 并在判定记录留痕。

三条件全满足 → 生成 code-fix 轻量修复任务（``agents/code-fix.md`` 车道，主树
直接修复）+ 子集重验（失败场景 ∪ ``depends_on`` 前置链（递归）∪ 以失败场景
为前置的下游场景（递归），未实跑场景沿用上一轮原判定并标注来源）；任一条件
不满足 → 既有 bug-found→fix SPEC 整轮路径原样。fastlane 修复失败回落整轮时
``_verify_fail_rounds``（验证轮预算）由回落路径 ``family._do_spec_bug_found``
按整轮失败同账单点递增，本模块只递增车道私有连败计数（STATE 字段
``_fastlane_fail_streak``，单一写点约定见 ``_bump_fail_streak`` 注释）；
同一验证轮连续 2 次 fastlane 修复后仍失败强制回落整轮。
修复 diff 不豁免既有 code-review/交付物门禁（轻量 run 走同一 ``_execute_agent``
收口链路，门禁照常）。

子集重验独立可用（不依赖 verdict 缓存能力合入：直接以子集场景集作为本轮
执行集构造引擎执行，绕过缓存逻辑）。

跨模块公开读取面（无下划线前缀）：``load_judge_bugs``（验证裁决产物
``bugs[]`` 读取，spec 戳 + status=bug-found 门）与 ``parse_line_level``
（行级定位解析）——分流判据与升级告警根因注入（
``family._collect_root_cause_lines``）同源消费这两个公开名；跨模块消费
MUST NOT 绕过公开面直取下划线私有名。
"""

from __future__ import annotations

import copy
import json
import re
import time
import uuid
from pathlib import Path

# tmp+replace 原子写助手与 scenario_gate 写盘惯例同源：本模块 JSON 落盘点
# （fastlane_decision.json / test_scenarios.fastlane.json）会被后续流程回读，
# 裸写中途被 SIGKILL 会留截断文件（code-review 1eeac794401f）。
from core.pm_engine.verification.scenario_gate import atomic_write_text

# verify-progress 路径成分净化（口径同 verify_report.py 读侧与写侧
# engine._safe_component，code-review item a8a7ad6d880e）：spec_name 含
# 分隔符或纯点成分时裸拼会落到与 report.json 不同的（未净化）路径，判定
# 记录与子集场景文件脱离既有审计/读取面。本模块五处 verify-progress 拼接
# 点统一经 _verify_dir 收敛。spec-review 侧路径不在其列（写侧两侧均裸拼，
# 须与既有 spec 目录名逐字一致，不净化）。
from core.verify_engine.path_safety import safe_component

# VERIFIED_RESET_FIELDS（下方）引用的 STATE 字段常量：state_machine 是共同
# 底层、不反向依赖 pm_engine（经包 __init__ `from .engine import PMEngine`
# 拉起 engine 会成环），本模块向下单向引用无环。
from core.state_machine import (
    ENV_BLOCK_ROUNDS_FIELD,
    ENV_EXEMPTIONS_FIELD,
    # 升级冻结在飞修复顺延计数（evo-add-freeze-inflight-repair-mutex）：
    # verified 落定随本表清零（唯一归零点同语义，见下方表内条目）
    ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD,
    # 人工介入终态判别（code-review item 6bb57e5ad08e）：收敛回读按仓库既有
    # 冻结双判据（FROZEN_FIELD 在位 / error 以 FREEZE_ERROR_PREFIX 开头，同
    # branch_guard.resolve_env_blocked_reset_path 口径；评审冻结等机器冻结经
    # freeze_for_human 也写 frozen=True 一并命中）豁免连败记账。
    FREEZE_ERROR_PREFIX,
    FROZEN_FIELD,
    INCONCLUSIVE_ATTEMPTS_FIELD,
    LEGACY_DEGRADE_LAST_REASON_FIELD,
    LEGACY_DEGRADE_STREAK_FIELD,
    # fix-scheduled-reverify-survive-restart D1：排程重验等待态清零集单点
    # （verified 落定收口随本表展开，与 verdict_evidence/unfreeze_spec 同源）
    REVERIFY_STATE_RESET_FIELDS,
    SCENARIO_REVISION_PENDING_FIELD,
    VERIFY_INFRA_RETRY_STREAK_FIELD,
    VERIFY_INFRA_ROUNDS_FIELD,
    VERIFY_REDO_COUNT_FIELD,
)

# fastlane 触发阈值：judge 归因修复影响面文件数上限（minor-defect-fastlane 条件②）
FASTLANE_MAX_AFFECTED_FILES = 3
# 同一验证轮连续 fastlane 修复失败回落阈值（minor-defect-fastlane 条款：
# 连续 2 次失败强制回落整轮 fix SPEC 路径，防轻量通道打转）
FASTLANE_MAX_CONSECUTIVE_FAILURES = 2
# STATE 字段：连续 fastlane 失败计数（`_` 前缀随 STATE 往返持久化）
FASTLANE_STREAK_FIELD = "_fastlane_fail_streak"
# findings 中视为「judge 争议/裁决」的条目 type 关键词（不区分大小写子串匹配）
DISPUTED_FINDING_KEYWORDS = ("dispute", "adjudication")

# ── verified 收口清零/复位字段集（code-review item e143213f2b45）单源 ──────
# 主路径 pipeline._apply_verified 与 legacy 车道 verified 收口两处 update_spec
# 的清零清单此前逐字手工镜像维护，历史上已发生过单侧漏改的漂移（fastlane
# streak：legacy 侧 bfe2b17dcfe2 补漏、主路径 efbdab0801f3 补漏）——收敛为
# 本表，两消费点同引 `**VERIFIED_RESET_FIELDS`，字段演进只改本表。
# 置于 fastlane 而非 state_machine：表须收编 FASTLANE_STREAK_FIELD（本模块
# 字段），而 state_machine 反向 import 本模块会经 core.pm_engine 包
# __init__（from .engine import PMEngine）拉起 engine 成环依赖；fastlane 仅
# 向下依赖 stdlib + scenario_gate + core.state_machine，无环。
VERIFIED_RESET_FIELDS = {
    # add-fail-counter-budget D1：inconclusive（含 judge 自述环境暂停）连续
    # 轮次计数随 verified 放行清零，恢复 judge 生命周期正计。
    INCONCLUSIVE_ATTEMPTS_FIELD: 0,
    # add-verify-parallel-backoff / design D2：verified 属健康轮，降档并行度
    # 同轮复位（与 _inconclusive_attempts 同生命周期）。
    "_verify_parallel_override": None,
    # add-fail-counter-budget D1：验证 PASS 是 _verify_fail_rounds 的唯一
    # 归零点——跨修复周期累计的失败计数在此清零并持久化，打回重派/修复
    # 收工等中间转换不再归零。
    "_verify_fail_rounds": 0,
    # evo-infra-failure-budget-exempt R3：_verify_infra_rounds 与
    # _verify_fail_rounds 同生命周期——验证 PASS 唯一归零点，避免跨周期
    # 累计导致 dashboard 展示失真。
    VERIFY_INFRA_ROUNDS_FIELD: 0,
    # fix-daemon-lifecycle-races D3：验证自然通过（verified 落定）是
    # _verify_redo_count（重启恢复重验计数）的清零点，与 _verify_fail_rounds
    # 清零点对齐；人工 unfreeze_spec 亦清零。
    VERIFY_REDO_COUNT_FIELD: 0,
    # add-blocked-reverify-lane D3：env 阻塞轮次唯一自动清零点=验证通过
    # （PASS 唯一归零点同语义）；处置复位/恢复/fix 链等中间转换不清零。
    ENV_BLOCK_ROUNDS_FIELD: 0,
    # evo-verify-infra-retry-lane D2：infra-retry 专用连续重派计数随验证
    # PASS 清零（两个清零点之一；另一清零点=unfreeze_spec 清零清单，
    # 同一原子写）。
    VERIFY_INFRA_RETRY_STREAK_FIELD: 0,
    # evo-fix-env-exemption-gate-conflict-… 2.2：豁免生命周期随 verified
    # 落定收口——豁免只在被验周期内生效（场景级豁免若跨周期残留，会把
    # 后续无关 env 失败在 TTL 窗口内一并洗白）；修订待重验旗标同点清除
    # （修订后场景已收敛，不再留给下一 episode 的升级入口消费）。
    ENV_EXEMPTIONS_FIELD: None,
    SCENARIO_REVISION_PENDING_FIELD: False,
    # minor-defect-fastlane：verified 收口同步清零 fastlane 连败计数
    # （efbdab0801f3）。streak 此前仅在 fastlane 收敛点清零——正常整轮
    # verified 不经该点，跨验证周期残留的旧连击会让后续 fastlane 首败即被
    # 误判逼近熔断阈值、提前回落整轮。与收敛点清零并存幂等。
    FASTLANE_STREAK_FIELD: 0,
    # evo-add-freeze-inflight-repair-mutex：升级冻结在飞修复顺延计数随
    # verified 落定清零（另一清零点=冻结落地随冻结写 extra_updates 原子
    # 复位）——顺延后在飞修复收敛、验证通过的 episode 不留陈旧计数，
    # 后续升级轮的「连续顺延」从 0 起算，防跨 episode 残留使上限误触。
    ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD: 0,
    # fix-worktree-lock-release-degrade-gate D4：legacy 连续降级熔断计数随
    # 验证轮成功推进（verified 落定）清零（三个清零点之一；另两处=
    # admin 处置复位 _RETRY_COUNTER_RESETS / 人工解冻 unfreeze_spec）——
    # 验证成功即「连续降级」链条断裂，后续首次失败重新获得既有降级机会。
    LEGACY_DEGRADE_STREAK_FIELD: 0,
    LEGACY_DEGRADE_LAST_REASON_FIELD: None,
    # fix-scheduled-reverify-survive-restart D1：排程重验等待态三字段随
    # verified 落定收口（重验窗口已消费）——标记/来源/仍未来的退避截止
    # 残留一并清零（清零集单点 REVERIFY_STATE_RESET_FIELDS 展开，与
    # unfreeze_spec / 恢复路径拾起 / bug-found 落定四处同源）。
    **REVERIFY_STATE_RESET_FIELDS,
}

# 仓库相对路径形态（judge 归因文本中的影响面文件）：
# 目录前缀形态（core/…、tests/…、bin/…；前缀后必须出现路径分隔符，
# 纯点分模块链如 core.pm_engine.verification.x 不计入影响面）或任意
# 目录前缀 + 可识别扩展名的文件名。两分支都要求匹配文本带 `/` 目录
# 前缀才采信（code-review item 5d0fa93f52e8）：裸文件名分支会把点分
# 模块链末段（…verification.fastlane.py）误提取成 fastlane.py，与上方
# 「纯点分模块链不计入影响面」声明相反，且被 build_fastlane_items 单
# 失败场景兜底用作 item["file"] 指向仓库根不存在/错误路径。
_AFFECTED_PATH_RE = re.compile(
    r"\b(?:core|bin|docs|tests|agents|scripts|src|fenixd|fenix-harness)[\w\-]*/[\w\-./]*\.[A-Za-z0-9]+"
    r"|[\w\-]+(?:/[\w\-]+)+\.(?:py|md|ya?ml|json|toml|ts|tsx|js|jsx|vue|html|css|scss|svelte)\b"
)


def _verify_dir(project_root, spec_name: str) -> Path:
    """``.fenix/verify-progress/<spec>/`` 单点拼接（spec_name 经净化）。

    与写侧 engine._write_progress/_save_report 及读侧 verify_report.py 同
    口径（``safe_component``，code-review item a8a7ad6d880e）：病理形态
    spec_name 时 fastlane_decision.json / test_scenarios.fastlane.json 才
    不会落到与 report.json 不同的未净化路径。
    """
    return (
        Path(project_root) / ".fenix" / "verify-progress"
        / safe_component(spec_name)
    )


def fastlane_decision_path(project_root, spec_name: str) -> Path:
    """判定记录落盘路径：``.fenix/verify-progress/<spec>/fastlane_decision.json``。"""
    return _verify_dir(project_root, spec_name) / "fastlane_decision.json"


def disputed_findings(result) -> list:
    """结果 dict findings 中 dispute/adjudication 类条目（保序）。

    先例 ``branch_guard._disputed_deliverables``：findings 由 LLM/agent 产出，
    元素非 dict 时忽略（不抛穿）；顶层非 dict（如旧格式落盘的裸 findings
    数组）同样按无条目处理。type 字段子串匹配 dispute/adjudication
    （覆盖 deliverable-dispute / pending-interaction-adjudication 等变体）。
    """
    if not isinstance(result, dict):
        return []
    findings = result.get("findings")
    if not isinstance(findings, (list, tuple)):
        return []
    out: list = []
    for f in findings:
        if not isinstance(f, dict):
            continue
        ftype = str(f.get("type") or "").strip().lower()
        if any(kw in ftype for kw in DISPUTED_FINDING_KEYWORDS):
            out.append(f)
    return out


def has_dispute_signal(pipeline, spec_name: str) -> tuple:
    """条件③：judge/实现/验证结果文件 findings 是否含争议条目。

    读取先例 ``branch_guard._disputed_deliverables``：从 run 结果文件的
    findings 读 dispute/adjudication 类条目。对全部存在且可读、归属本
    spec 的候选做条目**并集**判定（命中任一即有争议）——judge 专属结果
    文件无争议时，实现侧写在共享根文件的 deliverable-dispute 仍须被看到，
    不得按「首个可读候选」短路（docstring 条件③口径是 judge/实现/验证
    结果文件 findings 的并集）。信号机制缺失（候选均不存在/不可读/无
    findings）按「无争议」fail-open，返回 ``(False, 留痕)``
    ——留痕供判定记录说明证据来源与缺失方向。

    Returns:
        (has_dispute, evidence)：has_dispute=True 表示存在争议条目（不走
        fastlane）；evidence 为判定依据的简短描述。
    """
    root = pipeline._context.project_root
    # 结果文件候选（按具体度降序；排序仅影响 evidence 罗列顺序，并集
    # 判定不因先后短路）：
    # 1. judge 结果文件 .fenix/verify-progress/<spec>/.fenix-run-result.json
    #    （本轮裁决落点，与 escalation._judge_bugs_declare_env 的 primary
    #    同源；路径自带 spec 隔离，免跨 spec 戳校验）；
    # 2. 项目根共享 .fenix/.fenix-run-result.json（跨 spec 单例，实现/验证
    #    agent 收尾契约的唯一落点）；
    # 3. spec-review 副本。
    shared_root_result = Path(root) / ".fenix" / ".fenix-run-result.json"
    candidates = [
        (
            _verify_dir(root, spec_name)
            / ".fenix-run-result.json"
        ),
        shared_root_result,
        Path(root) / ".fenix" / "spec-review" / spec_name / ".fenix-run-result.json",
    ]
    unreadable: list = []
    checked: list = []  # (path, 该候选命中的争议条目)
    for path in candidates:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            # 不可读 fail-open（按无争议），留痕于 evidence（不可读≠缺失）
            unreadable.append(path)
            continue
        # 跨 spec 归属校验：共享文件残留的可能是其它 spec 实现轮的结果——
        # spec 戳为非空字符串且与当前 spec 不符时不据此判定（既防误挡本
        # spec，也防本 spec 争议被其它 spec 后写覆写后误放行）。口径对齐
        # dashboard.data.artifacts._load_run_result：缺 spec 戳的旧格式
        # 文件仍采信；spec 专属副本路径自带隔离，不校验。
        if path == shared_root_result and isinstance(data, dict):
            stamp = data.get("spec")
            if isinstance(stamp, str) and stamp and stamp != spec_name:
                continue
        checked.append((path, disputed_findings(data)))
    # 「存在但不可读」的留痕拼进 evidence：不带说明则审计面丢失本轮曾
    # 不可读这一事实（docstring「留痕供判定记录说明证据来源与缺失方向」）
    note = (
        f"（另有 {len(unreadable)} 个候选不可读: "
        f"{', '.join(str(p) for p in unreadable)}）"
        if unreadable
        else ""
    )
    if checked:
        hits = [h for _p, path_hits in checked for h in path_hits]
        # 罗列用完整路径（与下方 unreadable 留痕同口径）：三个候选文件名
        # 相同，仅凭 name 无法区分命中 spec 专属副本还是共享根残留
        names = ", ".join(str(p) for p, _h in checked)
        if hits:
            types = sorted({str(h.get("type")) for h in hits})
            return True, f"{names} findings 含争议条目: {types}{note}"
        return False, (
            f"{names} findings 无 dispute/adjudication 条目"
            f"（fail-open 无争议）{note}"
        )
    if unreadable:
        # 存在但损坏/不可读：留痕区分于「缺失」，避免审计者朝文件缺失方向排障
        return False, (
            "结果文件不可读（按无争议 fail-open）: "
            + ", ".join(str(p) for p in unreadable)
        )
    return False, "结果文件缺失（信号机制缺失按无争议 fail-open）"


def _affected_path_reject_reason(path: str) -> str:
    """影响面路径合法性校验：返回拒绝理由；合法形态返回空串。

    纵深防御（code-review item 8ef8abb289ac）：归因文本是 LLM 产出，提取
    结果会写进 code-fix item 的 ``file`` 键——code-fix 车道在主树直接修复，
    伪造路径（``core/../../x.py`` 逃出仓库根）可把修复动作引向仓库之外，
    故提取后即拒两类形态：
    - 含「..」路径段（目录穿越）；
    - 绝对路径形态（前导 ``/``——``fenix-harness/`` 前缀剥离可把 ``fenix-harness//x.py``
      归一成 ``/x.py``，绝对形态并非正则不可达）。
    普通仓库相对路径（core/pm_engine/x.py）不受影响。
    """
    if not path:
        return "空路径"
    if path.startswith("/"):
        return "绝对路径形态"
    if ".." in path.split("/"):
        return "含..路径段"
    return ""


def extract_affected_files(attribution_text, logger=None) -> list:
    """从 judge 归因文本提取影响面文件清单（repo 相对路径，去重保序）。

    含「..」路径段或绝对路径形态的条目直接丢弃（``_affected_path_reject_
    reason``），经 ``logger`` WARNING 留痕（可缺省——本函数无 pipeline
    绑定，生产调用方 judge_affected_files 传 ctx.logger）。
    """
    if not attribution_text or not isinstance(attribution_text, str):
        return []
    seen: list = []
    for m in _AFFECTED_PATH_RE.findall(attribution_text):
        # 前缀归一（code-review c2e0ab174d70）：judge 以绝对路径
        # /root/fenix-harness/core/… 提及影响面时，\b 词边界落在 root/ 与
        # fenix-harness 之间，会提取出 fenix-harness/core/… 形态的伪仓库相对路径；
        # 剥去该前缀还原仓库相对形态，保证注入 code-fix item 的 file
        # 键恒为仓库相对路径（仓库布局无 fenix-harness/ 子目录前缀，归一无
        # 误伤）。归一后去重，同文件双形态不重复入列。
        for _prefix in ("fenix-harness/", "fenixd/"):
            if m.startswith(_prefix):
                m = m[len(_prefix):]
                break
        reject = _affected_path_reject_reason(m)
        if reject:
            if logger is not None:
                logger.warning(
                    "pm_engine",
                    f"fastlane 影响面路径不合法已丢弃（{reject}）: {m}",
                )
            continue
        if m not in seen:
            seen.append(m)
    return seen


def judge_affected_files(pipeline, spec_name: str) -> tuple:
    """条件②：judge 归因的修复影响面文件清单。

    从 ``.fenix/verify-progress/<spec>/judge_attribution.json`` 逐条目
    attribution 摘要提取仓库路径并集。

    Returns:
        (files|None, evidence)：files=None 表示归因产物不可读（按「不满足」
        保守回落整轮——证据缺失不误入优化通道）；files 为空列表时同样按
        「不满足」处理（无归因＝影响面不可判定）。
    """
    path = (
        _verify_dir(pipeline._context.project_root, spec_name)
        / "judge_attribution.json"
    )
    if not path.exists():
        return None, f"judge_attribution.json 缺失: {path.name}（影响面不可判定，保守回落）"
    # 读取经 judge_files.load_attribution 归一化：唯一写入方
    # verdict_evidence._handle_scenario_requeue 经 save_attribution 落盘的
    # 顶层是 {"format_version", "scenarios": [...], "saved_at"} dict（逐场景
    # 条目在 scenarios 键下），直接 json.loads 后要求顶层 list 会恒判「结构
    # 非法」致条件②永不满足、fastlane 轻量通道失效；归一化读取天然兼容旧
    # 格式整块归因的自动迁移，缺失/损坏/结构非法统一返回 None（同保守回落）。
    from core.verify_engine.judge_files import load_attribution

    data = load_attribution(Path(pipeline._context.project_root), spec_name)
    if not isinstance(data, dict):
        return None, "judge_attribution.json 不可读/结构非法（影响面不可判定，保守回落）"
    entries = data.get("scenarios") or []
    files: list = []
    for e in entries:
        if isinstance(e, dict):
            text = str(e.get("attribution") or "")
        else:
            text = str(e or "")
        for f in extract_affected_files(text, logger=pipeline._context.logger):
            if f not in files:
                files.append(f)
    return files, f"judge_attribution 提取影响面 {len(files)} 文件: {files}"


def _scenario_view(s):
    """统一场景条目视图：``(id, depends_on, raw)``。

    兼容两种形态——``load_scenarios`` 返回的 ``TestScenario`` 对象（属性
    ``id``/``depends_on``，``to_dict()`` 序列化）与纯 dict（键
    ``scenario_id``/``id``/``depends_on``）。非识别形态返回 ``("", [], None)``
    由调用方忽略（不抛穿）。
    """
    if isinstance(s, dict):
        return (
            str(s.get("scenario_id") or s.get("id") or ""),
            list(s.get("depends_on") or []),
            s,
        )
    sid = str(getattr(s, "id", "") or "")
    return sid, list(getattr(s, "depends_on", None) or []), s


def subset_scenario_ids(scenarios, failed_id: str) -> list:
    """子集重验场景集：失败场景 ∪ depends_on 前置链（递归）∪ 下游场景（递归）。

    下游纳入防修复波及依赖方而漏验：以失败场景（或其前置）为 ``depends_on``
    前置的场景全部并入（不动点迭代）。scenarios 为场景列表（``TestScenario``
    对象或场景 dict，见 core/verify_engine/scenarios.py 契约）。
    """
    by_id: dict = {}
    for s in scenarios or []:
        sid, _deps, _raw = _scenario_view(s)
        if sid:
            by_id[sid] = s
    if failed_id not in by_id:
        # 失败场景不在场景集（定义漂移）：退化为仅失败场景本身
        return [failed_id]
    subset = {failed_id}
    # 前置链（递归上溯）
    stack = [failed_id]
    while stack:
        cur = stack.pop()
        _sid, deps, _raw = _scenario_view(by_id.get(cur))
        for dep in deps:
            dep = str(dep)
            if dep and dep not in subset:
                subset.add(dep)
                stack.append(dep)
    # 下游（递归下探，不动点）
    changed = True
    while changed:
        changed = False
        for sid, s in by_id.items():
            if sid in subset:
                continue
            _sid, deps, _raw = _scenario_view(s)
            if {str(d) for d in deps} & subset:
                subset.add(sid)
                changed = True
    return [sid for sid in by_id if sid in subset]


def merge_subset_report(prev_report, subset_report) -> dict:
    """合并子集重验报告与上一轮报告：未实跑场景沿用上一轮原判定并标注来源。

    重验报告 MUST 含全量场景判定（minor-defect-fastlane spec 子集重验条款）：
    实跑场景取子集报告最新判定；其余场景全量回填上一轮原判定（pass 沿用
    通过结论，warning/blocked-env 等原样保留 classification 等侧车消费字段）
    并附 ``source: "carried-over: fastlane subset reverify"`` 标注——非 pass
    场景若丢弃，合并报告 total 缩水、warning streak 侧车按「不在本轮场景集」
    剪枝清零，triage 连续计数被收敛静默打断。
    """
    merged = copy.deepcopy(subset_report) or {}
    executed_ids = {
        str(sc.get("scenario_id") or sc.get("id") or "")
        for sc in (subset_report or {}).get("scenarios") or []
        if isinstance(sc, dict)
    }
    carried = []
    for sc in (prev_report or {}).get("scenarios") or []:
        if not isinstance(sc, dict):
            continue
        sid = str(sc.get("scenario_id") or sc.get("id") or "")
        if not sid or sid in executed_ids:
            continue
        # 未实跑场景全量回填（不只 pass）：warning 等非 pass 场景若丢弃，
        # 合并报告 total 缩水（少于冻结场景集），warning streak 侧车按
        # 「不在本轮场景集」剪枝清零——triage 连续计数被静默打断。
        entry = copy.deepcopy(sc)
        if sc.get("status") in ("pass", "passed"):
            entry["source"] = "carried-over: fastlane subset reverify（沿用上一轮通过结论）"
        else:
            entry["source"] = (
                "carried-over: fastlane subset reverify（未实跑，沿用上一轮原判定）"
            )
        carried.append(entry)
    # 场景列表取 merged 自身的 deepcopy 副本，避免与原 subset_report 共享条目引用
    merged["scenarios"] = list(merged.get("scenarios") or []) + carried
    # summary 重算（全部场景判定齐备）——口径对齐
    # pipeline._merge_cached_scenario_results（warnings/blocked_env 恒在场，
    # blocked-env 并入 warnings，下游按 key 直读不 KeyError/误读）
    passed = failed = errors = warnings = blocked_env = 0
    for sc in merged["scenarios"]:
        st = sc.get("status")
        if st in ("pass", "passed"):
            passed += 1
        elif st == "warning":
            warnings += 1
        elif st in ("fail", "failed"):
            failed += 1
        elif st == "error":
            errors += 1
        elif st == "blocked-env":
            blocked_env += 1
        # 兜底档按取值反选（code-review item eae9aed25460）：对齐
        # engine._build_report 的 legal_tiers 口径——缺 status 键或取值不在
        # 任何约定分档（含上方沿用的 passed/failed 别名档，合并输入两轮条目
        # 均由引擎原样落盘、畸形值会跨轮延续）的条目计入 errors，保证 total
        # 恒等于各分档之和，合并报告不出现缺口、errors 不少计
        else:
            errors += 1
    warnings += blocked_env  # blocked-env 并入 warnings（同 _merge_cached_scenario_results 口径）
    merged["summary"] = {
        "total": len(merged["scenarios"]),
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "warnings": warnings,
        "blocked_env": blocked_env,
        "carried_over": len(carried),
    }
    return merged


def record_decision(pipeline, spec_name: str, decision: dict) -> None:
    """判定过程与所选路径落盘（可追溯为何走/不走 fastlane）+ 日志留痕。

    落盘失败只记 warning（判定记录是审计面，不阻断验证主流程）。
    """
    path = fastlane_decision_path(pipeline._context.project_root, spec_name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(decision)
        payload["spec"] = spec_name
        payload["recorded_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        atomic_write_text(
            path, json.dumps(payload, ensure_ascii=False, indent=2)
        )
    except (OSError, TypeError, ValueError) as e:
        pipeline._context.logger.warning(
            "pm_engine", f"fastlane 判定记录落盘失败 '{spec_name}'（不阻断）: {e}"
        )
    pipeline._context.logger.info(
        "pm_engine",
        f"fastlane 判定 '{spec_name}': path={decision.get('path')} "
        f"eligible={decision.get('eligible')} reasons={decision.get('reasons')}",
    )


def evaluate_fastlane(pipeline, spec_name: str) -> dict:
    """fastlane 三条件判定（minor-defect-fastlane spec 判定阈值条款）。

    评估 ①失败场景数=1 ②影响面≤3 文件 ③无争议，全程条件细节随判定落盘
    （record_decision），所选路径可追溯。不产生任何状态变更。
    条件①的数据来源是盘上 report.json（pipeline._failed_scenario_ids 重新
    读取），不消费调用方内存中的报告对象。

    Returns:
        {"eligible", "path", "failed_id", "subset_ids", "affected_files",
         "conditions": {...}, "reasons": [...]}
    """
    ctx = pipeline._context
    reasons: list = []
    conditions: dict = {}

    # ① 失败场景数 = 1
    failed_ids = pipeline._failed_scenario_ids(spec_name)
    single_ok = len(failed_ids) == 1
    failed_id = failed_ids[0] if single_ok else None
    conditions["single_failure"] = {
        "ok": single_ok,
        "failed_scenarios": failed_ids,
    }
    if not single_ok:
        reasons.append(f"条件①不满足：失败场景数 {len(failed_ids)} ≠ 1")

    # ② judge 影响面 ≤ FASTLANE_MAX_AFFECTED_FILES（不可读按不满足，保守回落）
    files, evidence2 = judge_affected_files(pipeline, spec_name)
    files_ok = files is not None and 0 < len(files) <= FASTLANE_MAX_AFFECTED_FILES
    conditions["affected_files"] = {
        "ok": files_ok,
        "files": files,
        "evidence": evidence2,
    }
    if not files_ok:
        reasons.append(
            f"条件②不满足：影响面 {len(files) if files is not None else '不可判定'} "
            f"文件（阈值 ≤{FASTLANE_MAX_AFFECTED_FILES}）—— {evidence2}"
        )

    # ③ 无争议（信号缺失按无争议 fail-open，留痕）
    has_dispute, evidence3 = has_dispute_signal(pipeline, spec_name)
    conditions["no_dispute"] = {"ok": not has_dispute, "evidence": evidence3}
    if has_dispute:
        reasons.append(f"条件③不满足：{evidence3}")

    eligible = single_ok and files_ok and not has_dispute

    # 子集场景集（失败场景 ∪ 前置链 ∪ 下游）——条件①不满足时为空
    subset_ids: list = []
    if failed_id:
        try:
            from core.verify_engine.scenarios import load_scenarios

            scenarios_path = (
                _verify_dir(ctx.project_root, spec_name) / "test_scenarios.json"
            )
            scenarios = load_scenarios(scenarios_path) if scenarios_path.exists() else []
            subset_ids = subset_scenario_ids(scenarios, failed_id)
        except Exception as e:  # 场景定义不可读：退化为仅失败场景
            ctx.logger.warning(
                "pm_engine",
                f"fastlane 子集计算退化 '{spec_name}'（仅失败场景）: {e!r}",
            )
            subset_ids = [failed_id]

    decision = {
        "eligible": eligible,
        "path": "fastlane" if eligible else "full-round",
        "failed_id": failed_id,
        "subset_ids": subset_ids,
        "affected_files": files or [],
        "conditions": conditions,
        "reasons": reasons or ["三条件全满足"],
    }
    record_decision(pipeline, spec_name, decision)
    return decision


def subset_reverify(pipeline, spec_name: str, subset_ids: list) -> dict:
    """子集重验：以子集场景集作为本轮执行集执行（独立可用，绕过缓存逻辑）。

    从既有场景文件过滤出子集写 ``test_scenarios.fastlane.json`` 后复用既有
    stage2 引擎执行段（``_execute_stage2``：可达性自愈 + 引擎执行），返回
    ``{"ok", "report", "reason"}``。ok=True 表示子集全部通过。
    """
    from core.verify_engine.scenarios import load_scenarios

    ctx = pipeline._context
    verify_dir = _verify_dir(ctx.project_root, spec_name)
    scenarios_path = verify_dir / "test_scenarios.json"
    if not scenarios_path.exists():
        return {"ok": False, "report": None, "reason": "场景文件缺失，子集重验无法执行"}
    try:
        scenarios = load_scenarios(scenarios_path)
    except (ValueError, OSError) as e:
        # OSError（权限/exists 检查与 open 之间文件被清的 TOCTOU）与
        # ValueError 同按失败回落整轮，免异常沿裁决路径上抛——口径对齐
        # evaluate_fastlane 同调用点的 except Exception 兜底
        return {"ok": False, "report": None, "reason": f"场景文件不可读或验收失败: {e}"}

    want = {str(s) for s in subset_ids or []}
    subset = [s for s in scenarios if _scenario_view(s)[0] in want]
    if not subset:
        return {"ok": False, "report": None, "reason": "子集场景为空（id 不在场景集）"}

    # TestScenario 对象走 to_dict() 序列化（load_scenarios 契约），dict 原样
    subset_payload = [
        s.to_dict() if hasattr(s, "to_dict") else s for s in subset
    ]
    subset_path = verify_dir / "test_scenarios.fastlane.json"
    try:
        atomic_write_text(
            subset_path, json.dumps(subset_payload, ensure_ascii=False, indent=2)
        )
    except OSError as e:
        # 写盘失败（磁盘满/权限等）按 fastlane 失败回落整轮，维持返回值契约
        return {"ok": False, "report": None, "reason": f"子集场景文件写盘失败: {e}"}
    env_error, report, _app_reachable, _reach_note, aborted = pipeline._execute_stage2(
        spec_name, verify_dir, subset_path, skip_prune=True
    )
    if aborted:
        return {"ok": False, "report": None, "reason": "应用不可达 fail-fast（子集重验中止）"}
    if env_error is not None:
        return {"ok": False, "report": None, "reason": f"环境错误: {env_error}"}
    if not isinstance(report, dict):
        return {"ok": False, "report": None, "reason": "子集重验报告不可读"}
    # 残缺报告守卫：summary 缺失或计数非法时 remaining 恒为 0，会把未经验证
    # （甚至零场景实跑）的报告误判为通过后收敛 verified（绕开失败归因管道），
    # 按重验失败回落整轮（与既有子集重验失败分支同构）。
    summary = report.get("summary")
    if not isinstance(summary, dict) or not all(
        isinstance(summary.get(k), int) and not isinstance(summary.get(k), bool)
        for k in ("passed", "failed", "errors")
    ):
        return {
            "ok": False,
            "report": None,
            "reason": "子集重验报告缺 summary 或计数非法",
        }
    # 场景覆盖核对：引擎对子集文件每个场景（含异常路径）都产出一条结果，
    # 报告实跑 id 集 MUST 覆盖写入子集文件的场景集且非空，否则按重验失败
    # 回落整轮。
    executed = {
        str(sc.get("scenario_id") or sc.get("id") or "")
        for sc in report.get("scenarios") or []
        if isinstance(sc, dict)
    }
    run_ids = {
        sid for sid, _deps, _raw in (_scenario_view(s) for s in subset) if sid
    }
    if not executed or not run_ids.issubset(executed):
        return {
            "ok": False,
            "report": None,
            "reason": "子集重验报告场景覆盖不全",
        }
    # 通过判定口径与整轮一致：blocked-env 是环境性失败（引擎单列
    # summary.blocked_env、并入 warnings 总数，engine._build_report 与
    # pipeline._merge_cached_scenario_results 同口径；整轮对 blocked_env>0
    # 判 inconclusive 不落 verified），只按 failed+errors 判会把环境阻塞
    # 误当「子集全部通过」送入收敛路径。warning 结局（带告诫通过）不阻断
    # 收敛，故显式计 blocked_env 而非整个 warnings 计数（后者已含 blocked-env，
    # 直接累加会双计）。
    # blocked_env 容错与紧邻守卫同口径：旧 report 无该字段（引擎读为 0）
    # 故不纳入严格 isinstance 校验，但非数值脏值经 int() 抛 ValueError 会沿
    # 裁决路径上抛跳过记账与报告回写——按重验失败回落整轮（走既有失败返回
    # 路径，不新增异常上抛）。
    try:
        _blocked_env = int(summary.get("blocked_env", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return {
            "ok": False,
            "report": None,
            "reason": "子集重验报告 summary.blocked_env 计数非法",
        }
    remaining = (
        int(summary.get("failed", 0) or 0)
        + int(summary.get("errors", 0) or 0)
        + _blocked_env
    )
    return {
        "ok": remaining == 0,
        "report": report,
        "reason": (
            f"子集重验通过（{summary.get('passed', 0)} 场景）"
            if remaining == 0
            else (
                f"子集重验仍有 {remaining} 个非 PASS"
                + (
                    f"（含 {_blocked_env} 个 blocked-env，环境阻塞未完成验证）"
                    if _blocked_env
                    else ""
                )
            )
        ),
    }


# 派发前连通预检顺延的 error 文案前缀（单源：runner._dispatch_connectivity_
# preflight 的 raise 文案；runner attempt 循环 catch-all 按同前缀豁免一跳终态
# ——code-review item 1484191af795）。fastlane 承接按同前缀识别 infra 顺延，
# 不把纯 infra 瞬断计入车道连败计数（code-review item 6f480588344c）。
PREFLIGHT_DEFERRED_ERROR_PREFIX = "dispatch deferred: connectivity preflight failed"


# ── 受理重验执行根含修复（evo-fix-fastlane-reverify-repair-visibility）──────
# 受理上下文（pipeline 实例属性键；并发验证轮按 spec_name 键控隔离，与
# _stage2_user_blocked 同范式）。值形态：
# {"branch": 修复分支名, "wt_path": 修复 worktree 路径, "tip": 分支 tip sha,
#  "run_id": code-fix run id, "exec_root_saw_repair": bool(阶段2 执行根决策
#  回填——本轮执行根是否实际包含修复), "serving_note": str(实例供给留痕)}
# 「fastlane 台账 status=fixed」事实随上下文写入携带：写点唯一在 code-fix
# run success 之后（dispatch_minor_defect_fastlane 受理段），无 success 即无
# 上下文——执行根决策/可达性门禁/空转对账均按上下文缺席零感知走既有口径。
FASTLANE_REPAIR_CONTEXT_ATTR = "_fastlane_repair_context"
# fastlane 轻量修复 run_id 前缀（受理段派发写点单源；runner._finalize_success
# 延迟清理判据与此逐字一致——runner 侧经延迟导入本常量消费，勿双写漂移）。
FASTLANE_RUN_ID_PREFIX = "code-fix-fastlane-"


def _get_repair_reverify_context(pipeline, spec_name: str):
    """读取本轮受理上下文；缺席/异形返回 None（零感知口径）。"""
    cache = getattr(pipeline, "__dict__", {}).get(FASTLANE_REPAIR_CONTEXT_ATTR)
    entry = cache.get(spec_name) if isinstance(cache, dict) else None
    if isinstance(entry, dict) and entry.get("wt_path") and entry.get("branch"):
        return entry
    return None


def _clear_repair_reverify_context(pipeline, spec_name: str) -> None:
    """清本轮受理上下文（幂等；缓存 dict 本体保留——并发轮其它 spec 条目不动）。"""
    cache = getattr(pipeline, "__dict__", {}).get(FASTLANE_REPAIR_CONTEXT_ATTR)
    if isinstance(cache, dict):
        cache.pop(spec_name, None)


def _set_repair_reverify_context(pipeline, spec_name: str, *, branch: str,
                                 wt_path: str, run_id: str) -> dict | None:
    """写入受理上下文（分支 tip 就地 rev-parse；失败返回 None 不写上下文）。

    「台账 status=fixed」＝code-fix run success 受理事实的载体：写点唯一在
    受理段（fix_result.success 之后），上下文在册即受理在册。
    """
    ctx = pipeline._context
    try:
        r = subprocess_run_git_tip(ctx.project_root, branch)
    except Exception as e:  # noqa: BLE001 — tip 解析失败不写上下文（零感知回落）
        ctx.logger.warning(
            "pm_engine",
            f"受理上下文写入失败（tip 解析异常，重验按既有 main 域执行）"
            f"'{spec_name}': {branch}: {type(e).__name__}: {e}",
        )
        return None
    if not r:
        ctx.logger.warning(
            "pm_engine",
            f"受理上下文写入失败（修复分支 tip 不可解析，重验按既有 main 域"
            f"执行，空转对账失败面兜底）'{spec_name}': {branch}",
        )
        return None
    entry = {
        "branch": branch,
        "wt_path": str(wt_path),
        "tip": r,
        "run_id": str(run_id or ""),
        "exec_root_saw_repair": False,
        "serving_note": "",
    }
    pipeline.__dict__.setdefault(FASTLANE_REPAIR_CONTEXT_ATTR, {})[spec_name] = entry
    ctx.logger.info(
        "pm_engine",
        f"受理上下文已登记 '{spec_name}': 分支={branch} tip={r[:12]} "
        f"wt={wt_path}（受理重验执行根含修复）",
    )
    return entry


def subprocess_run_git_tip(project_root, ref: str) -> str:
    """``git rev-parse --verify <ref>`` 薄封装；成功返回 tip sha，失败空串。"""
    import subprocess

    try:
        r = subprocess.run(
            ["git", "-C", str(project_root), "rev-parse", "--verify", str(ref)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if r.returncode == 0:
        return r.stdout.strip()
    return ""


def _ensure_repair_branch_serving(pipeline, spec_name: str) -> str:
    """在修复 worktree 内构建被测实例并注册 serving 条目（1.1 主案供给侧）。

    复用 ``_serve_repair_branch_instance``（serving 单源）：static/command 两
    型按契约承接，实例就绪探活与场景 origin 改写经既有 ``_finalize_static``
    收尾。返回留痕 note（空串=无 serve 契约，纯 cli 形态由快照基线承接）。
    失败不炸穿承接主链——note 留痕后子集重验按既有 main 域执行，空转对账
    （1.3）在失败面兜底。
    """
    entry = _get_repair_reverify_context(pipeline, spec_name)
    if entry is None:
        return ""
    ctx = pipeline._context
    wt_path = str(entry["wt_path"])
    if not Path(wt_path).is_dir():
        note = f"修复 worktree 不存在（受理段供给跳过）: {wt_path}"
        entry["serving_note"] = note
        ctx.logger.warning("pm_engine", f"受理重验实例供给跳过 '{spec_name}': {note}")
        return note
    try:
        from core.pm_engine.verification import load_verify_contract

        contract = load_verify_contract(ctx.project_root, ctx.logger)
    except Exception as e:  # noqa: BLE001 — 契约读取异常按无契约回落（同 _ensure_app_reachable 口径）
        contract = None
        ctx.logger.warning(
            "pm_engine",
            f"受理重验契约读取异常（按无契约回落）'{spec_name}': "
            f"{type(e).__name__}: {e}",
        )
    if contract is None or not getattr(contract, "serve", None):
        note = "修复分支无 serve 契约（纯 cli 形态，快照基线承接）"
        entry["serving_note"] = note
        ctx.logger.info("pm_engine", f"受理重验实例供给 '{spec_name}': {note}")
        return note
    canonical = _verify_dir(ctx.project_root, spec_name) / "test_scenarios.json"
    try:
        ok, _ub, note = pipeline._serve_repair_branch_instance(
            spec_name, wt_path, entry.get("tip") or "", contract, canonical,
        )
    except Exception as e:  # noqa: BLE001 — 供给异常不炸穿承接主链
        ok, note = False, f"修复分支实例供给异常: {type(e).__name__}: {e}"
    entry["serving_note"] = note
    if ok:
        ctx.logger.info(
            "pm_engine",
            f"受理重验修复分支实例已就位 '{spec_name}': {note}",
        )
    else:
        ctx.logger.warning(
            "pm_engine",
            f"受理重验修复分支实例供给失败（重验按既有 main 域执行，空转对账"
            f"失败面兜底）'{spec_name}': {note}",
        )
    return note


def _repair_reverify_idle_audit(pipeline, spec_name: str) -> dict | None:
    """受理重验空转对账（1.3 防御层）：修复对执行根不可见时返回诊断载荷。

    判据（三条全满足才判空转；任一不满足返回 None＝修复在执行根可见或
    失败与修复可见性无关，照常计数升级）：

    ① 本轮受理上下文在册（台账 status=fixed 事实随上下文携带）；
    ② 执行根未含修复（``exec_root_saw_repair`` 未置位——阶段2 决策点在
       修复 serving 收编/快照基线切修复分支时置位；主树域/HEAD 快照域
       执行均不可见分支内修复）；
    ③ 修复分支 ref 仍存在且 tip 未合回 main（``git merge-base --is-ancestor
       tip HEAD`` 非祖先——已合回则修复经 main 域可见，失败是真失败）；
       分支 ref 已消失（修复永久丢失）不判空转，照常计数走整轮重修。
    """
    entry = _get_repair_reverify_context(pipeline, spec_name)
    if entry is None:
        return None
    if entry.get("exec_root_saw_repair"):
        return None
    ctx = pipeline._context
    branch = str(entry.get("branch") or "")
    tip = str(entry.get("tip") or "")
    tip_now = subprocess_run_git_tip(ctx.project_root, branch)
    if not tip_now:
        return None  # 分支 ref 已消失：修复永久丢失，照常计数（非空转）
    if tip and tip_now != tip:
        tip = tip_now  # 重验窗内分支被推进：以现 tip 为准
    import subprocess

    try:
        mb = subprocess.run(
            ["git", "-C", str(ctx.project_root),
             "merge-base", "--is-ancestor", tip, "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        merged_back = mb.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        # 对账原语异常：不判空转（保守照常计数，宁多计不误豁免——豁免会
        # 绕过升级闸门连败口径，误豁免方向与 infra_classify 同纪律）
        ctx.logger.warning(
            "pm_engine",
            f"受理重验空转对账 merge-base 异常（按不空转照常计数）"
            f"'{spec_name}': {type(e).__name__}: {e}",
        )
        return None
    if merged_back:
        return None  # 已合回：修复经 main 域可见，失败照常计数
    return {
        "branch": branch,
        "tip": tip[:12],
        "wt_path": str(entry.get("wt_path") or ""),
        "serving_note": str(entry.get("serving_note") or ""),
        "reason": (
            "受理重验空转：修复分支在册（台账 status=fixed）且未合回 main"
            f"（tip {tip[:12]} 非 HEAD 祖先），但执行根未含修复"
            f"（exec_root_saw_repair=False{serving_tail(entry)}）——"
            "本轮重验结论不构成对修复的裁决，不计升级连败、顺延重判"
        ),
    }


def serving_tail(entry) -> str:
    """空转诊断载荷的实例供给尾注（serving_note 有值时拼 ``，note=``）。"""
    note = str(entry.get("serving_note") or "")
    return f"，note={note}" if note else ""


def _record_reverify_idle_deferral(pipeline, spec_name: str, audit: dict,
                                   failed_id: str | None = None) -> dict:
    """受理重验空转顺延出口（对齐 PREFLIGHT_DEFERRED infra 顺延形态）。

    记账纪律（1.3 条款逐字兑现）：
    - 不递增 ``_verify_fail_rounds``（升级闸门连败）：返回 ``dispatched=True``
      短路调用方 ``on_spec_bug_found``（family._do_spec_bug_found 单一写点
      不触达），也不追加 fail_history 条目——升级冻结无从触发；
    - 车道私有 streak（``_fastlane_fail_streak``）照常递增：它防的是车道
      打转（连续 2 次空转后既有熔断回落整轮，届时升级闸门按既有口径接管），
      与升级闸门连败计数是两个口径——不递增则持久空转（如修复构建持续失败）
      无界循环白烧 code-fix 预算；递增失败按快照+1 降档（同
      ``_bump_fail_streak`` 容错口径，不阻断顺延）；
    - 诊断信号：record_decision（stage=reverify-idle-deferred，入
      _MINOR_DEFECT_FALLBACK_STAGES 互斥白名单——本事件已由承接派发处置过
      一轮 code-fix，冻结前分流不得对同一事件重复分流）+ WARNING 留痕；
      ``failed_id`` 随记录携带（互斥守卫对账键，形态同 _bump_fail_streak
      写点），None 时守卫按不互斥 fail-open（既有豁免语义）；
    - 顺延：spec 滞留 bug-found，由 event_bus 周期恢复对滞留 bug-found 态
      re-trigger spec_bug_found 重判（既有周期重判通道，零新增机制）。
    """
    ctx = pipeline._context
    sm = ctx.state_machine
    streak = 1
    try:
        final = sm.bump_counters(spec_name, {FASTLANE_STREAK_FIELD: 1})
        streak = int(final.get(FASTLANE_STREAK_FIELD, 0) or 0)
    except Exception as e:
        try:
            streak = int((sm.read_one(spec_name) or {}).get(
                FASTLANE_STREAK_FIELD, 0) or 0) + 1
        except Exception:
            streak = 1
        ctx.logger.warning(
            "pm_engine",
            f"'{spec_name}' 空转顺延车道 streak 递增失败（按快照+1 降档，"
            f"非阻断）: {type(e).__name__}: {e}",
        )
    ctx.logger.warning(
        "pm_engine",
        f"受理重验空转 '{spec_name}': {audit.get('reason')}（不计升级连败、"
        f"不追加 fail_history，车道 streak={streak}，滞留 bug-found 周期重判）",
    )
    record_decision(pipeline, spec_name, {
        "eligible": True,
        "path": "fastlane",
        "stage": "reverify-idle-deferred",
        "reason": audit.get("reason"),
        "branch": audit.get("branch"),
        "tip": audit.get("tip"),
        "streak": streak,
        "failed_id": failed_id,
    })
    return {
        "dispatched": True,
        "converged": False,
        "idle_deferred": True,
        "reason": audit.get("reason"),
        "streak": streak,
    }


def _is_connectivity_preflight_deferral(error_text) -> bool:
    """判别 code-fix 承接派发失败是否为派发前连通预检顺延（infra 瞬断）。

    runner._dispatch_connectivity_preflight（维护车道白名单中唯一经 attempt
    循环的是 code-fix）在 DNS 不可达时先于 Popen raise RuntimeError(前缀
    文案...)：进程从未启动、未向 provider 发出任何请求。该异常被 runner
    catch-all 按同前缀豁免一跳终态（不计秒挂、不判瞬断、不进切链冷却）后经
    _exhausted_result 原样透传 error。此处消费同一文案前缀契约，与 runner
    侧判别逐字一致，不做二次改写。
    """
    return str(error_text or "").startswith(PREFLIGHT_DEFERRED_ERROR_PREFIX)


def dispatch_minor_defect_fastlane(pipeline, spec_name: str, decision: dict) -> dict:
    """fastlane 承接：code-fix 轻量修复任务 → 子集重验 → 收敛/回落。

    Returns:
        {"dispatched": bool, "converged": bool, "reason": str}
        dispatched=True 表示本轮已由 fastlane 承接（调用方 MUST NOT 再走
        bug-found→fix SPEC 整轮派生）；False 表示承接失败/被熔断，调用方
        沿既有整轮路径继续。

    轮次语义：每次 fastlane 修复失败递增 STATE ``_fastlane_fail_streak``（车道
    私有熔断计数）；``_verify_fail_rounds`` 验证轮预算不在本层递增，由回落
    整轮路径（family._do_spec_bug_found）单点记账（单一写点约定，见
    ``_bump_fail_streak`` 注释）。连续
    FASTLANE_MAX_CONSECUTIVE_FAILURES 次失败强制回落整轮（不再发起 fastlane）。
    例外：派发前连通预检顺延（``_is_connectivity_preflight_deferral`` 命中，
    infra 瞬断）不计入连败计数，留痕后同样回落整轮。
    子集重验通过收敛走 ``_apply_verified``（与整轮 verified 同一收口：门禁
    不豁免），收敛即清零 streak。
    """
    ctx = pipeline._context
    sm = ctx.state_machine

    def _bump_fail_streak(reason: str) -> dict:
        # 锁内原子递增（_bump_counter 同范式）：锁外快照读改写会与其它写者
        # 互相覆盖丢增量。
        # 单一写点约定（code-review item 96cd9f5a32d2）：本函数只递增车道私有
        # 熔断计数 FASTLANE_STREAK_FIELD；``_verify_fail_rounds``（验证轮预算）
        # 由回落整轮路径 family._do_spec_bug_found 单点递增——本函数返回
        # dispatched=False 后 pipeline._apply_bug_found 恒走 on_spec_bug_found，
        # 若在此预记一笔，inplace 模式（bug_repair_mode 未配置缺省）会对同字段
        # 再递增一次，同一轮验证失败使 MAX_VERIFY_FAIL_ROUNDS 冻结闸门预算
        # 前进 2、提前冻结且冻结文案「连续失败第 N 轮」轮次虚高（derive 模式
        # legacy 路径不递增同字段只记 1，两模式预算代价还不一致）。收敛到回落
        # 路径单点后两模式口径一致：inplace 经 _do_spec_bug_found 的
        # bump_counters 递增；derive 的 legacy 派生闭环本就不消费该字段（其
        # 失控防护是族谱 governor，MAX_VERIFY_FAIL_ROUNDS 冻结闸门仅存在于
        # inplace 分支）——两模式均为「fastlane 失败 ≡ 本模式整轮失败同账」。
        # bump_counters 含 STATE 磁盘 IO，单独容错（code-review item
        # 6bccd253529c，比照 escalation 同类 bump 写点「写盘失败仅留痕不
        # 阻断」口径的按快照+1 降档）：IO 异常沿 dispatch_minor_defect_
        # fastlane 抛出会中断调用方（family._do_spec_bug_found /
        # pipeline._apply_bug_found）本轮 bug-found 路由。失败按快照+1 降档
        # （快照读取亦失败按 1 兜底），本轮增量未落由下一轮 bump_counters
        # 按磁盘现值补记，回落记账语义不变。
        try:
            final = sm.bump_counters(spec_name, {FASTLANE_STREAK_FIELD: 1})
            streak = final.get(FASTLANE_STREAK_FIELD, 0)
        except Exception as e:
            try:
                streak = int((sm.read_one(spec_name) or {}).get(
                    FASTLANE_STREAK_FIELD, 0) or 0) + 1
            except Exception:
                streak = 1
            ctx.logger.warning(
                "pm_engine",
                f"'{spec_name}' fastlane 连败计数原子递增失败（按快照+1 降档，"
                f"增量未落盘，非阻断回落记账）: {type(e).__name__}: {e}",
            )
        outcome = {
            "dispatched": False,
            "converged": False,
            "reason": reason,
            "streak": streak,
        }
        record_decision(pipeline, spec_name, {
            "eligible": True,
            "path": "full-round",
            "stage": "dispatch-failed",
            "reason": reason,
            "streak": streak,
            # 键名对齐 evaluate_fastlane 判定记录的 failed_id（code-review
            # item 72112c70dbb2）：原 decision_of 承载的实为失败场景 id，
            # 键名与值语义错位、审计需回读源码才能对账。
            "failed_id": decision.get("failed_id"),
        })
        return outcome

    def _record_preflight_deferral(error_text: str) -> dict:
        # 派发前连通预检顺延（网关瞬断/日网络窗）≠ fastlane 修复失败：进程
        # 从未启动、修复从未发生（runner 侧同型豁免见 code-review item
        # 1484191af795——不计秒挂/不判瞬断）。此前误入 _bump_fail_streak 会
        # 把纯 infra 顺延计入车道熔断计数：网络窗内连续两轮顺延即触发
        # FASTLANE_MAX_CONSECUTIVE_FAILURES 熔断，fastlane 通道在该 spec 收敛
        # 前长期失效。命中时不递增 _fastlane_fail_streak（对齐 arbiter 车道
        # 「预检失败不计连败计数」的 infra/judgment 分级口径，code-review
        # item 6f480588344c），WARNING 留痕后回落整轮，由既有节奏自然接续。
        # _verify_fail_rounds 预算仍由回落路径 family._do_spec_bug_found
        # 单点记账（单一写点约定不变）。
        ctx.logger.warning(
            "pm_engine",
            f"fastlane 承接 '{spec_name}' 派发被连通预检顺延（infra 瞬断，"
            f"非修复失败，不计入车道连败计数，回落整轮）: {error_text[:200]}",
        )
        record_decision(pipeline, spec_name, {
            "eligible": True,
            "path": "full-round",
            "stage": "preflight-deferred",
            "reason": (
                "派发前连通预检失败顺延（infra 瞬断，非 fastlane 修复失败，"
                "不计连败）——回落整轮路径"
            ),
            "failed_id": decision.get("failed_id"),
        })
        return {
            "dispatched": False,
            "converged": False,
            "reason": "派发前连通预检失败顺延（infra 瞬断，不计连败）——回落整轮",
        }

    # 连续失败熔断：强制回落整轮（防轻量通道打转）。阈值前置 STATE 读取
    # 比照 _bump_fail_streak 的降档范式（code-review item 4c55e099fa58）：
    # IO 失败按 streak=0 fail-open 到承接路径，WARNING 留痕不阻断。
    try:
        entry = sm.read_one(spec_name) or {}
    except Exception as e:
        entry = {}
        ctx.logger.warning(
            "pm_engine",
            f"'{spec_name}' fastlane 熔断阈值前置 STATE 读取失败"
            f"（按 streak=0 降档，fail-open 到承接路径）: "
            f"{type(e).__name__}: {e}",
        )
    try:
        streak = int(entry.get(FASTLANE_STREAK_FIELD, 0) or 0)
    except (TypeError, ValueError, OverflowError):
        streak = 0
    if streak >= FASTLANE_MAX_CONSECUTIVE_FAILURES:
        outcome = {
            "dispatched": False,
            "converged": False,
            "reason": (
                f"连续 {streak} 次 fastlane 修复失败，强制回落整轮 fix SPEC 路径"
                f"（已消耗修复轮次计入预算）"
            ),
            "streak": streak,
        }
        record_decision(pipeline, spec_name, {
            "eligible": True,
            "path": "full-round",
            "stage": "streak-circuit-break",
            "reason": outcome["reason"],
            "streak": streak,
        })
        return outcome

    # ① code-fix 轻量修复任务（agents/code-fix.md 车道，主树直接修复）
    failed_id = str(decision.get("failed_id") or "")
    # 失败场景转单（evo-fix-fastlane-items-dispatch 1.2）：派发前把失败场景
    # （场景 ID/涉及文件/根因行号/根因说明）构造为 items，经 _execute_agent
    # 新参 detail 注入（runner 对 code-fix 与 repair 同样透传）。条目键名严格
    # 按 prompt_builder._CODE_FIX_ITEM_FIELDS 白名单映射——场景 ID→item_id、
    # 文件→file、行号→line、根因→description；MUST NOT 使用白名单外键名
    # （否则序列化整键剔除、注入被静默架空）。修复结构性空转：历史形态
    # code-fix 载具恒拿 "[]"（run 归档 thinking 自证 items 为空）。
    items = build_fastlane_items(
        pipeline, spec_name,
        failed_ids=[failed_id] if failed_id else [],
        affected_files=decision.get("affected_files"),
    )
    # detail 顶层键失败上下文标记（evo-fix-fastlane-items-dispatch 1.3 消费面）：
    # _CODE_FIX_ITEM_FIELDS 只约束 items 条目、不约束 detail 顶层键——
    # prompt_builder 据此在 items 空时出 WARNING 留痕，消灭静默空转。
    detail = {
        "items": items,
        "has_failed_scenarios": True,
        "dispatch_source": "minor-defect-fastlane",
    }
    # 随单附指纹（evo-add-repair-claim-fingerprint-gate 1.1）：bug-found 派发
    # 写点已把被修场景失败指纹持久化到 STATE，此处注入 code-fix 车道申报自检
    # （detail 顶层键不受 items 白名单约束）；无基线置 null 不阻断派发。
    from core.pm_engine.verification.repair_claim_gate import (
        dispatch_fingerprint_detail,
    )

    detail.update(dispatch_fingerprint_detail(sm, spec_name))
    # 随机中缀与 spec_review 同口径：秒级时间戳同秒重派会生成与上一轮逐字
    # 相同的 run_id（下游以整串 run_id 作转录/在飞关联键）；随机段置于 epoch
    # 尾段之前，保住尾段数字形态供按「-」尾段解析秒级时间戳的取径。
    run_id = f"{FASTLANE_RUN_ID_PREFIX}{spec_name}-{uuid.uuid4().hex[:6]}-{int(time.time())}"
    ctx.logger.info(
        "pm_engine",
        f"fastlane 承接 '{spec_name}': 派发 code-fix 轻量修复 run {run_id}"
        f"（失败场景={failed_id}，影响面={decision.get('affected_files')}，"
        f"items={len(items)} 条）",
    )
    # 接线判定前移至属性解析（code-review item 5f1ed1409eb8）：AttributeError
    # 只在 ctx.agent_runner（或其 _execute_agent 成员）解析失败时按「接线故障」
    # ERROR 留痕；调用本身落入通用 except Exception——执行体内部属性链访问
    # 漏出的同型异常不再被误冠接线故障文案误导排障。两条路径回落记账同走
    # _bump_fail_streak，语义不变。
    try:
        _execute_agent = ctx.agent_runner._execute_agent
    except AttributeError as e:
        # 接线故障（context 未绑定 agent_runner，如桩 context 漏成员）≠ 真实
        # 修复失败：每次 eligible 必然复现、白耗验证轮预算（连续 2 次即熔断
        # 车道），ERROR 级醒目留痕以便与真实修复失败区分排障。
        ctx.logger.error(
            "pm_engine",
            f"fastlane 接线故障 '{spec_name}': ctx.agent_runner 不可用（{e!r}）"
            "——车道无法派发 code-fix，请检查 PipelineContext.agent_runner 绑定",
        )
        return _bump_fail_streak(f"code-fix 轻量修复派发异常: {e!r}（回落整轮）")
    try:
        fix_result = _execute_agent(spec_name, "code-fix", run_id, detail=detail)
    except Exception as e:
        # 预检顺延形态前置判别（infra 瞬断不计连败，见 _record_preflight_
        # deferral）；正常 runner 路径该异常已被 catch-all 转为失败结果返回，
        # 此分支命中属兜底（异常直抛路径），判别口径与结果分支一致。
        if _is_connectivity_preflight_deferral(str(e)):
            return _record_preflight_deferral(str(e))
        return _bump_fail_streak(f"code-fix 轻量修复派发异常: {e!r}（回落整轮）")
    if not getattr(fix_result, "success", False):
        _dispatch_error = str(getattr(fix_result, "error", "") or "")
        if _is_connectivity_preflight_deferral(_dispatch_error):
            return _record_preflight_deferral(_dispatch_error)
        return _bump_fail_streak(
            f"code-fix 轻量修复失败: {getattr(fix_result, 'error', '')!r}（回落整轮）"
        )

    # ── 受理上下文 + 修复分支实例（evo-fix-fastlane-reverify-repair-visibility
    # 1.1/1.2 主案）──code-fix run success（＝fastlane 台账 status=fixed 受理
    # 事实）后：① runner 侧延迟清理已保留修复 worktree（_finalize_success 按
    # FASTLANE_RUN_ID_PREFIX 前缀交接 handed_off，不再即时删目录——12-03 实证
    # 重验前约 47s 目录已被清）；② 此处登记受理上下文并在修复 worktree 内构建
    # 被测实例注册 serving 条目，子集重验执行根经既有 serving-worktree 决策路
    # （pipeline._execute_stage2）收编修复分支。供给失败不阻断承接主链（重验
    # 按既有 main 域执行，1.3 空转对账在失败面兜底）。
    _repair_setup = _setup_repair_reverify(pipeline, spec_name, fix_result, run_id)
    try:
        # ②③ 子集重验 + 收敛（evo-fix-fastlane-items-dispatch：与冻结前分流共用
        # 通道 _fastlane_reverify_and_converge，回落记账仍走本车道 _bump_fail_streak）
        subset_ids = [str(s) for s in decision.get("subset_ids") or [failed_id] if s]
        return _fastlane_reverify_and_converge(
            pipeline, spec_name,
            run_id=run_id, subset_ids=subset_ids,
            record_failure=_bump_fail_streak,
            # failed_id 透传（code-review item f666adbe31a1）：收敛段异常抛穿前
            # 补写的承接处置记录携带本事件对账键，互斥守卫据此拦截二次分流。
            failed_id=failed_id or None,
        )
    finally:
        # 1.2 后半：受理重验终态后清理照常回收（收敛/回落/异常抛穿全出口覆盖；
        # 修复分支保留供 merge-back，终态与 runner cleanup(success=True) 一致）。
        _teardown_repair_reverify(pipeline, spec_name, _repair_setup)


def _setup_repair_reverify(pipeline, spec_name: str, fix_result, run_id: str) -> dict:
    """受理段：受理上下文写入 + 修复分支实例构建（返回回收留痕摘要）。

    实例定位失败（runner 未回传 wt_path / 目录已失联 / tip 不可解析）零
    上下文零供给——子集重验按既有 main 域执行，1.3 空转对账失败面兜底。
    """
    branch = str(getattr(fix_result, "branch", "") or "")
    wt_path = str(getattr(fix_result, "worktree_path", "") or "")
    setup = {"branch": branch, "wt_path": wt_path, "ctx": None, "serving_note": ""}
    if not branch or not wt_path or not Path(wt_path).is_dir():
        pipeline._context.logger.warning(
            "pm_engine",
            f"受理重验实例定位失败（零上下文，重验按既有 main 域执行）"
            f"'{spec_name}': branch={branch!r} wt_path={wt_path!r} "
            f"exists={Path(wt_path).is_dir() if wt_path else False}",
        )
        return setup
    entry = _set_repair_reverify_context(
        pipeline, spec_name, branch=branch, wt_path=wt_path, run_id=run_id,
    )
    setup["ctx"] = entry
    if entry is not None:
        setup["serving_note"] = _ensure_repair_branch_serving(pipeline, spec_name)
    return setup


def _teardown_repair_reverify(pipeline, spec_name: str, setup: dict | None = None) -> None:
    """受理重验终态后清理照常回收（1.2 后半；全出口覆盖、逐项容错）。

    - 被测实例拆除：``_evict_spec_serving`` 单点（stop 实例/注销 servers.json
      登记/驱逐缓存条目；幂等，无条目安全空转）；
    - 修复 worktree 回收：``git worktree remove --force``（``_remove_serving_
      worktree`` 薄封装）——**分支保留供 merge-back**，终态与 runner 侧
      ``cleanup(success=True)`` 一致；runner 延迟清理交接的目录由本点回收，
      回收失败仅 WARNING 留痕（分支仍在，不阻断收口；滞留目录由既有
      stale sweep 周期兜底）；
    - 受理上下文清除：异常路径同样清除（防上下文跨轮残留把后续无关验证轮
      的执行根误指向已回收目录——执行根决策/可达性门禁均按上下文在册短路）。
    """
    entry = _get_repair_reverify_context(pipeline, spec_name)
    ctx = pipeline._context
    try:
        pipeline._evict_spec_serving(spec_name)
    except Exception as e:  # noqa: BLE001 — 实例拆除失败不阻断 worktree 回收
        ctx.logger.warning(
            "pm_engine",
            f"受理重验实例拆除失败（非阻塞）'{spec_name}': {type(e).__name__}: {e}",
        )
    wt_path = str((entry or {}).get("wt_path") or (setup or {}).get("wt_path") or "")
    if wt_path and Path(wt_path).is_dir():
        try:
            pipeline._remove_serving_worktree(wt_path)
        except Exception as e:  # noqa: BLE001 — 回收失败留痕（分支仍在，sweep 兜底）
            ctx.logger.warning(
                "pm_engine",
                f"受理重验修复 worktree 回收失败（非阻塞，分支保留）"
                f"'{spec_name}': {wt_path}: {type(e).__name__}: {e}",
            )
    _clear_repair_reverify_context(pipeline, spec_name)


def _fastlane_reverify_and_converge(pipeline, spec_name, *, run_id, subset_ids,
                                    record_failure, failed_id=None):
    """fastlane ② 子集重验 + ③ 收敛共用段（承接与冻结前分流同通道）。

    record_failure: 失败回落记账回调（reason -> outcome dict）。minor-defect
    承接传 ``_bump_fail_streak``（车道私有 streak 单一写点）；冻结前分流传
    不递增任何计数器的留痕回调——``_verify_fail_rounds`` 由回落路径
    family._do_spec_bug_found 的 bump_counters 单点递增（单一写点约定见
    ``_bump_fail_streak`` 注释），本通道两种记账都不碰该字段。

    failed_id: 当前失败场景 id（code-review item f666adbe31a1）。重验/指纹
    门/收敛段异常抛穿前补写的承接处置记录（stage ∈
    _MINOR_DEFECT_FALLBACK_STAGES）携带此键，供互斥守卫
    _minor_defect_lane_handled_current_event 对账本失败事件；None 时记录
    不带对账键、守卫按不互斥 fail-open（既有豁免语义）。
    """
    ctx = pipeline._context
    sm = ctx.state_machine

    # ② 子集重验（失败场景 ∪ 前置链 ∪ 下游）
    # 上一轮全量报告 MUST 在子集重验执行前读取：引擎经 _execute_stage2 会把
    # 仅含子集场景的报告覆写规范路径 report.json（engine._save_report），收敛
    # 时才读会把刚覆写的子集报告误当「上一轮」，carried-over 逻辑永无输入。
    from core.verdict_check import load_report, save_report

    prev_report = load_report(ctx.project_root, spec_name)

    def _restore_prev_report(reason_tag: str) -> None:
        # 回落整轮前回写上一轮全量报告（code-review item 0e4765165903：三处
        # 回落分支逐字镜像的回写块收敛为单一 helper，仅日志文案差异经
        # reason_tag 注入，防单侧漂移——VERIFIED_RESET_FIELDS 注释自述的
        # fastlane streak 两处各自补漏即同类前车）。prev_report 为 None
        # （本就无报告/不可读）按无报告语义跳过写盘；回写失败仅 WARNING
        # 留痕、不阻断回落记账（整轮验证随后会重写报告）。宽捕 Exception
        # 而非仅 OSError（code-review item 0e0851974092）：save_report 经
        # _atomic_write_json 对序列化失败可抛 TypeError/ValueError/
        # RecursionError，而下方重验/指纹门/收敛三段异常抛穿路径也复用本
        # helper，回写自身失败 MUST NOT 顶替原始异常改变抛穿语义。
        if prev_report is None:
            return
        try:
            save_report(ctx.project_root, spec_name, prev_report)
        except Exception as e:  # noqa: BLE001 — 回写失败留痕，不阻断回落/抛穿
            ctx.logger.warning(
                "pm_engine",
                f"fastlane {reason_tag}回落回写上一轮报告失败 '{spec_name}': {e!r}",
            )

    # 补写承接处置记录的共用写点（code-review item 0ac82d997a98，窗口自收敛
    # 段上移）：subset_reverify 内部 _execute_stage2 为裸调、修复申报指纹门
    # 各调用同收敛段一样按抛穿设计无本地容错——重验/指纹门段抛穿时判定文件
    # 最近记录仍是 evaluate_fastlane 的无 stage 判定记录，互斥守卫
    # _minor_defect_lane_handled_current_event 判不互斥，family 回落路径会
    # 对同一已花过一轮 code-fix 预算的失败事件再派一轮定向修复（白烧修复
    # 预算），正是 f666adbe31a1 补写记录要防的形态、只是原窗口未覆盖前段。
    # 故 reverify+指纹门+收敛段三段统一经本 helper 抛穿前先写 stage ∈
    # _MINOR_DEFECT_FALLBACK_STAGES 的承接处置记录（字段形态对齐
    # _bump_fail_streak 写点），except 块再原样 raise——调用方可见行为
    # 不变（仍回落整轮），仅保证任何抛穿路径都留下互斥判据。
    def _record_dispatch_failed_before_reraise(
        phase: str, err: Exception,
    ) -> None:
        # 补记自身失败仅 WARNING 留痕（比照转换失败留痕写点的非阻断口径），
        # 不得让记录写点失败顶替原异常改变抛穿语义。
        try:
            record_decision(pipeline, spec_name, {
                "eligible": True,
                "path": "full-round",
                "stage": "dispatch-failed",
                "reason": (
                    f"fastlane {phase}异常抛穿（回落整轮），补写承接处置"
                    f"记录防同一失败事件二次分流: {type(err).__name__}: {err}"
                ),
                "fix_run_id": run_id,
                "failed_id": failed_id,
            })
        except Exception as _rec_err:
            ctx.logger.warning(
                "pm_engine",
                f"'{spec_name}' fastlane {phase}异常承接处置记录补写失败"
                f"（非阻断，原异常照常抛穿）: "
                f"{type(_rec_err).__name__}: {_rec_err}",
            )

    try:
        reverify = subset_reverify(pipeline, spec_name, subset_ids)
    except Exception as _rev_err:
        # 抛穿前回写上一轮全量报告（code-review item 0e0851974092）：本段经
        # subset_reverify 内 _execute_stage2 已把仅含子集场景的报告覆写规范
        # report.json（engine._save_report），异常沿 _apply_bug_found 的
        # except 回落 family → dispatch_pre_freeze_fastlane 时，
        # evaluate_pre_freeze_diversion / _minor_defect_lane_handled_current_
        # event 经 _failed_scenario_ids 读到的正是子集残缺报告——失败场景 id
        # 集失真会同时污染分流形态判定与承接/分流互斥守卫的 failed_id 对账
        # （rid ∉ 失真集 → 守卫失效 → 同一已花一轮 code-fix 预算的事件可能
        # 被二次分流，恰是补写记录要防的形态）。回写失败非阻断（helper 内部
        # 吞掉自身异常），不影响下方补记与原异常抛穿；重验早段（报告尚未
        # 覆写）抛穿时回写为幂等重写，无副作用。
        _restore_prev_report("子集重验段异常抛穿")
        _record_dispatch_failed_before_reraise("子集重验段", _rev_err)
        raise
    if not reverify.get("ok"):
        # ── 受理重验空转对账（evo-fix-fastlane-reverify-repair-visibility 1.3
        # 防御层）──先于指纹门拒收与失败记账：修复提交不在执行根可见域时，
        # 本轮重验结论不构成对修复的裁决（无论失败形态），指纹门「指纹未
        # 变化」拒收与车道连败/升级闸门计数都不适用——判「受理重验空转」：
        # 不追加 fail_history、不计 fail_rounds、不触发升级冻结，诊断信号
        # 留痕后顺延（滞留 bug-found 由周期恢复 re-trigger 重判）。修复在
        # 执行根可见（audit 返回 None）时落回下方既有记账口径照常计数。
        _idle_audit = _repair_reverify_idle_audit(pipeline, spec_name)
        if _idle_audit is not None:
            _restore_prev_report("空转顺延")
            return _record_reverify_idle_deferral(
                pipeline, spec_name, _idle_audit, failed_id=failed_id or None,
            )

    try:
        # ── 修复申报受理指纹门（evo-add-repair-claim-fingerprint-gate 2.1·
        # fastlane 子集重验消费点）──
        # product 类修复申报受理记账 + 前置比对：无派单基线（首轮修复/旧链）跳过
        # （行为零变化）；子集重验通过＝被修场景已转 pass → 照常受理（记账放行）；
        # 仍有失败且新鲜轮报告在盘 → 比对被修面（scope=子集）新鲜侧指纹与派单
        # 指纹，未变化即拒收本轮申报（rejected 记账 + error 留痕含双方指纹值，
        # 不重入执行——本消费点之后的既有回落整轮路径按原样继续，仅记账与留痕
        # 增量，路由零变化）；指纹已变化照常受理。新鲜轮报告缺失（env abort/
        # 不可达）＝无新鲜轮可裁决，指纹门跳过（既有 env 回落路径接管）。
        from core.pm_engine.verification.repair_claim_gate import (
            VERDICT_REJECT_UNCHANGED,
            accept_repair_claim,
            collect_failed_fingerprints,
            envelope_fps,
            evaluate_fingerprint_gate,
            load_dispatch_fingerprint,
            reject_repair_claim,
        )

        _gate_dispatch_fps = envelope_fps(
            load_dispatch_fingerprint(sm, spec_name, logger=pipeline._context.logger)
        )
        if _gate_dispatch_fps:
            if reverify.get("ok"):
                accept_repair_claim(
                    pipeline, spec_name,
                    dispatch_fps=_gate_dispatch_fps, fresh_fps={},
                    source="fastlane 子集重验通过（被修场景已转 pass）",
                )
            else:
                _fresh_report = reverify.get("report")
                if isinstance(_fresh_report, dict):
                    _scope = {str(s) for s in subset_ids}
                    _fresh_fps = collect_failed_fingerprints(
                        _fresh_report, scope=_scope
                    )
                    _verdict, _detail = evaluate_fingerprint_gate(
                        _gate_dispatch_fps, _fresh_fps,
                        coverage="report", scope=_scope,
                    )
                    if _verdict == VERDICT_REJECT_UNCHANGED:
                        reject_repair_claim(
                            pipeline, spec_name,
                            verdict_detail=_detail,
                            dispatch_fps=_gate_dispatch_fps,
                            fresh_fps=_fresh_fps,
                            # 写点状态复核（item 42e5edeac7c8）：本写点被
                            # minor-defect 承接（transition bug-found 后）与冻结前
                            # 分流（family 原地打回三状态面放行，implemented/
                            # implementing=上轮已重置的滞后重放幂等放行）两流共用，
                            # 判据取两者处置面并集；代码-fix run+子集重验窗口内
                            # spec 被人工复位/并发推进出处置面时丢弃覆写。
                            expect_status=("bug-found", "implemented",
                                           "implementing"),
                        )
                    else:
                        accept_repair_claim(
                            pipeline, spec_name,
                            dispatch_fps=_gate_dispatch_fps,
                            fresh_fps=_fresh_fps,
                            source=f"fastlane 子集重验指纹已变化（{_detail}）",
                        )
    except Exception as _rev_err:
        # 抛穿前回写上一轮全量报告（code-review item 0e0851974092）：本段只
        # 消费 reverify 内存报告、自身不落盘，此刻盘上仍是子集重验覆写的
        # 残缺报告，回落读侧失真与补记口径同上方重验段；回写失败非阻断。
        _restore_prev_report("指纹门段异常抛穿")
        _record_dispatch_failed_before_reraise("指纹门段", _rev_err)
        raise
    if not reverify.get("ok"):
        # 回落整轮前回写上一轮全量报告：子集重验经 _execute_stage2 已把仅含
        # 子集场景的报告覆写规范 report.json，不回写则时间轴与报告消费方读到
        # 失真的 total/passed/failed 直到下一次全量验证（与成功路径 merged
        # 落盘对称）。空转顺延分支（上方）同口径回写后顺延，不落此记账。
        _restore_prev_report("失败")
        return record_failure(f"fastlane 子集重验未收敛: {reverify.get('reason')}")

    # ③ 收敛：合并报告（未实跑场景沿用上一轮通过结论并标注来源）后先落盘
    #    全量报告（引擎只写子集报告，不回写则 report.json 丢失全部未重验场景
    #    判定）再走既有 verified 收口（_apply_verified 与整轮同一门禁链，修复
    #    diff 不豁免门禁）；落盘失败抛穿由调用点回落整轮，不以残缺报告收敛。
    from types import SimpleNamespace

    merged = merge_subset_report(prev_report, reverify.get("report"))
    merged["fastlane"] = {
        "subset_ids": subset_ids,
        "fix_run_id": run_id,
        "note": "fastlane 子集重验收敛：实跑子集见 scenarios 其余沿用上一轮原判定",
    }
    # 收敛段异常抛穿前补写承接处置记录（code-review item f666adbe31a1，
    # 0ac82d997a98 起与上方重验/指纹门段共用同一 helper 窗口纪律）：本段
    # （save_report/状态转换/_apply_verified）按抛穿设计无本地容错，
    # 异常沿 dispatch_minor_defect_fastlane 冒到 pipeline._apply_bug_found
    # 的 except 后回落 on_spec_bug_found → family._do_spec_bug_found →
    # dispatch_pre_freeze_fastlane；此刻承接失败回落记录（stage=dispatch-
    # failed，_bump_fail_streak 写点）尚未落盘，互斥守卫
    # _minor_defect_lane_handled_current_event 读到的最近一次记录是
    # evaluate_fastlane 的无 stage 判定记录、判不互斥，分流会对同一已花过
    # 一轮 code-fix 预算的失败事件再派一轮定向修复（白烧修复预算）。故本
    # try 同样只补记录写点（见 _record_dispatch_failed_before_reraise）：
    # 抛穿前先写 stage ∈ _MINOR_DEFECT_FALLBACK_STAGES 的承接处置记录，
    # 再原样 raise——调用方可见行为不变（仍回落整轮），仅保证异常窗口内
    # 承接/分流互斥判据同样成立。
    _merged_saved = False
    try:
        save_report(ctx.project_root, spec_name, merged)
        # 落盘成功分界（code-review item 0e0851974092）：save_report 原子写
        # （temp+replace），此后抛穿时盘上已是全量 merged 报告（非子集残缺
        # 报告），except 不再回写上一轮报告；仅 save_report 自身抛穿（盘上
        # 仍是子集重验的覆写态）时在 except 内回写。
        _merged_saved = True
        # 状态机合法性：bug-found 状态下复用 _apply_verified 的 transition 到
        # verified 是非法转换（VALID_TRANSITIONS：BUG_FOUND 仅允许
        # [IMPLEMENTING, IMPLEMENTED]，转换被拒返回 False 而 _apply_verified 不
        # 检查返回值仍执行 verified 侧副作用——spec 滞留 bug-found 与全绿报告
        # 不一致，收敛落空且后续 full_scan 按 bug-found 再派生整轮 fix）。先走
        # 合法链 bug-found→implemented→testing（与 fix SPEC 整轮生命周期同构：
        # fix 完成 → 重新验证），再复用 _apply_verified 收口（内部
        # testing→verified + 门禁）。transition 返回 False（冻结剥离/非法）不得
        # 假收敛，回落整轮并留痕。
        _hops_done: list = []
        for _hop in ("implemented", "testing"):
            if not sm.transition(
                spec_name, _hop,
                trigger_run_id=run_id, agent_type="code-fix", channel="auto",
            ):
                if _hops_done:
                    # 中间跳已成功、后续跳被拒：spec 滞留中间态（如 implemented）
                    # 且 code-fix 修复已实际执行，而回落整轮的调用方仍按 bug-found
                    # 语义走 on_spec_bug_found 派生 fix SPEC，full_scan 对滞留态
                    # 父 spec 会直接重派验证，形成双轨修复。状态无合法回退路径
                    # （implemented→bug-found 非法），此处把滞留原因写 error 字段
                    # 留痕供排障/人工处置判别。
                    # 留痕写盘单独容错（code-review item 6bccd253529c，比照
                    # escalation blocked 处置写点的「写盘失败仅留痕不阻断」口径）：
                    # 本分支是转换失败的优雅回落路径，写盘失败若抛出会把「回落
                    # 整轮」变成异常冒出、中断调用方本轮路由。失败仅 WARNING
                    # 留痕（滞留态 error 未落盘），回落整轮照常。
                    try:
                        sm.update_spec(spec_name, {
                            "error": (
                                f"fastlane 收敛状态转换 '{spec_name}'→{_hop} 失败"
                                f"（非法/冻结），已迁移至 {'→'.join(_hops_done)}，"
                                f"code-fix 修复已执行（run {run_id}），回落整轮"
                            ),
                        })
                    except Exception as e:
                        ctx.logger.warning(
                            "pm_engine",
                            f"'{spec_name}' fastlane 转换失败留痕写盘失败（非阻塞，"
                            f"仍回落整轮）: {type(e).__name__}: {e}",
                        )
                # 回落整轮前回写上一轮全量报告：merged 报告已先于本转换链落盘规范
                # report.json（上方 save_report），转换失败 spec 滞留 bug-found/
                # implemented 按整轮处置，不回写则读侧（_failed_scenario_ids/
                # _detect_uniform_verify_failure/dashboard 展示）在窗口内读到与状态
                # 失真的乐观全绿报告（与子集重验失败回落、门禁拒绝回落两处对称）。
                _restore_prev_report("转换失败")
                return record_failure(
                    f"fastlane 收敛状态转换 '{spec_name}'→{_hop} 失败（非法/冻结），回落整轮"
                )
            _hops_done.append(_hop)
        pipeline._apply_verified(
            spec_name, SimpleNamespace(run_id=run_id), merged
        )
    except Exception as _conv_err:
        # 抛穿前补写承接处置记录（共用写点 _record_dispatch_failed_
        # before_reraise，补记失败非阻断），随后原样 raise 保抛穿语义。
        # save_report 自身抛穿（merged 未落盘，盘上仍是子集重验覆写的残缺
        # 报告）时同样回写上一轮全量报告（code-review item 0e0851974092，
        # 口径同重验/指纹门段）；merged 已落盘的抛穿不回写——盘上已是全量
        # 报告，非「子集残缺」形态。回写失败非阻断（helper 内部吞掉自身
        # 异常），不影响下方补记与原异常抛穿。
        if not _merged_saved:
            _restore_prev_report("收敛段落盘失败")
        _record_dispatch_failed_before_reraise("收敛段", _conv_err)
        raise
    # _apply_verified 内部六处门禁静默 early-return（env 豁免握手/进度核对/
    # 报告闸门/洗白门禁/ocr join 门禁/verified transition 被拒），返回值恒为
    # None、成败不可观测——回读状态机实况判定收敛是否真落定：仅 status 落在
    # 收敛集 {verified, done, pushed} 才清零 streak 并落盘 fastlane-converged。
    # 注意 verified 之后并非只有门禁拒绝一条出路：_apply_verified 尾部
    # on_spec_verified 会同步触发 verified→done→pushed 事件链（auto-push），
    # 本方法回读前 spec 可能已被推进到 done/pushed——同属真实收敛，不得与
    # 「门禁拒绝滞留 testing」混为一谈，否则对已终态 spec 虚增失败轮并令调用
    # 方走 bug-found 整轮处置（inplace 会把终态 spec 打回 implementing）。
    # 门禁拒绝时 spec 实际滞留 testing 未收口，若照旧清零连败计数并上报
    # converged=True，调用方（pipeline._do_spec_bug_found）见 dispatched=True
    # 即 return，不派生修复、不计失败轮，FASTLANE_MAX_CONSECUTIVE_FAILURES
    # 熔断在该路径永久失效。故 status 不在收敛集按 fastlane 本轮失败回落整轮
    # （record_failure 留痕）：返回 dispatched=False，调用方随即走既有整轮/
    # 闸门处置（inplace 原地打回直写 status / derive 派生 fix SPEC，均不经
    # transition 合法性校验，对滞留 testing 无副作用矛盾）。
    # status 缺失（不可观测，如无 status 字段的桩 store）按既有收敛行为放行：
    # 生产 STATE 记录恒带 status，「缺失」不构成门禁拒绝的证据，不据此误回落。
    # 回读容错（code-review item 4fb91bf13ff6）：read_one 经 read_all 直读
    # STATE.md，磁盘 IO/权限异常直接穿出（同仓 infra_classify._safe_read_one
    # docstring 口径），而本行已越过上方收敛段 try/except——两次 transition
    # 与 _apply_verified 已成功、spec 已落 verified/done/pushed，异常若冒到
    # pipeline._apply_bug_found 的 except 会对已收敛 spec 走整轮 bug-found
    # 处置。与「status 缺失按既有收敛行为放行」同语义：读失败按空条目继续
    # （不改变已成功的收敛结论），WARNING 留排查线索。
    try:
        _applied_entry = sm.read_one(spec_name) or {}
    except Exception as e:
        ctx.logger.warning(
            "pm_engine",
            f"'{spec_name}' fastlane 收敛回读 STATE 失败"
            f"（按空条目放行既有收敛结论）: {type(e).__name__}: {e}",
        )
        _applied_entry = {}
    _applied_status = str(_applied_entry.get("status", "") or "")
    if _applied_status and _applied_status not in ("verified", "done", "pushed"):
        # 人工介入终态豁免（code-review item 6bb57e5ad08e）：status 非收敛且
        # 冻结双判据命中（frozen 结构化标记在位 / error 以 FREEZE_ERROR_PREFIX
        # 开头，口径同 branch_guard.resolve_env_blocked_reset_path——评审冻结
        # 等机器冻结经 freeze_for_human 也写 frozen=True，一并命中）时，spec
        # 已被人工/处置接管而非 fastlane 本轮失败：不递增连败计数（把「人工
        # 接管」记成「车道失败」属归因混叠，会误推进熔断并在下一轮继续按
        # 回落语义尝试派发），回写上一轮报告留痕后直接返回 dispatched=False，
        # 既有冻结豁免语义接管（family 冻结写前复查放弃打回/递增的先例）。
        if _applied_entry.get(FROZEN_FIELD) or str(
            _applied_entry.get("error") or ""
        ).startswith(FREEZE_ERROR_PREFIX):
            _restore_prev_report("人工冻结")
            record_decision(pipeline, spec_name, {
                "eligible": True,
                "path": "full-round",
                "stage": "frozen-fallback",
                "reason": (
                    f"fastlane 收敛回读命中人工介入终态（status={_applied_status}，"
                    "冻结标记在位），不计连败回落"
                ),
            })
            ctx.logger.warning(
                "pm_engine",
                f"fastlane 收敛回读 '{spec_name}' 命中人工冻结终态"
                f"（status={_applied_status}）：不递增连败计数，回落整轮"
                "（既有冻结豁免语义接管）",
            )
            return {
                "dispatched": False,
                "converged": False,
                "matched": True,
                "reason": (
                    f"fastlane 收敛回读命中人工冻结终态（status={_applied_status}），"
                    "不计连败，既有冻结豁免语义接管"
                ),
            }
        # 门禁拒绝回落整轮前回写上一轮全量报告：与子集重验失败回落、转换失败
        # 回落两处对称——merged 报告（实跑子集全 pass + carried-over 沿用）
        # 已落盘规范 report.json，而 spec 实际滞留 testing 按 bug-found 走整轮
        # 处置，不回写则读侧（_failed_scenario_ids/_detect_uniform_verify_
        # failure/dashboard 展示）在窗口内读到与状态失真的乐观全绿报告。
        _restore_prev_report("门禁拒绝")
        return record_failure(
            f"fastlane 收敛门禁未通过（_apply_verified 后 status={_applied_status}"
            f"∉{{verified, done, pushed}}，spec 未收口），回落整轮"
        )
    # 真正收敛点（两次 transition 与 _apply_verified 全部成功之后）才清零
    # 连续失败计数：清零若前置到状态转换前，transition 被拒走
    # record_failure 时计数恒从 0 加回 1、在 0/1 间震荡，确定性转换失败
    # （冻结剥离/状态机口径变化）下永远达不到 FASTLANE_MAX_CONSECUTIVE_
    # FAILURES 熔断阈值，每个验证轮都会重新完整执行轻量修复与子集重验。
    # 收敛清零写盘单独容错（code-review item 6bccd253529c，比照 escalation
    # 同类 STATE 写点「写盘失败仅留痕不阻断」口径）：此时收敛已实锤（两次
    # transition 与 _apply_verified 均成功），写盘失败若抛出会把整轮收敛变
    # 成异常冒出、中断调用方路由；清零未落则 streak 滞留旧值——下一轮
    # fastlane 入口熔断判读提前误触回落（保守方向可接受），verified 收口
    # VERIFIED_RESET_FIELDS 幂等清零兜底。失败仅 WARNING 留痕，收敛返回照常。
    try:
        sm.update_spec(spec_name, {FASTLANE_STREAK_FIELD: 0})
    except Exception as e:
        ctx.logger.warning(
            "pm_engine",
            f"'{spec_name}' fastlane 收敛清零连败计数写盘失败（streak 滞留"
            f"旧值，verified 收口清零兜底，非阻断收敛）: "
            f"{type(e).__name__}: {e}",
        )
    record_decision(pipeline, spec_name, {
        "eligible": True,
        "path": "fastlane-converged",
        "stage": "converged",
        "reason": f"fastlane 修复 + 子集重验通过收敛（subset={subset_ids}）",
        "fix_run_id": run_id,
        "subset_ids": subset_ids,
    })
    return {
        "dispatched": True,
        "converged": True,
        "reason": f"fastlane 收敛（fix run={run_id}，子集={subset_ids}）",
    }


# ── 冻结前定向修复分流（evo-fix-fastlane-items-dispatch 2.1/2.3）────────────

# 分流触发阈值：失败场景数上限（design：失败场景数 ≤3 且 judge 根因行级定位）
FASTLANE_DIVERSION_MAX_FAILED_SCENARIOS = 3
# minor-defect 承接失败回落的判定记录 stage 集合（承接/分流互斥判据）
_MINOR_DEFECT_FALLBACK_STAGES = (
    "dispatch-failed",
    "streak-circuit-break",
    # 受理重验空转顺延（evo-fix-fastlane-reverify-repair-visibility 1.3）：
    # 本事件已由承接派发处置过一轮 code-fix（重验因修复不可见而裁决无效，
    # 顺延周期重判），冻结前分流 MUST NOT 对同一事件重复分流——与承接失败
    # 回落同一互斥白名单。记录带 failed_id 对账键（_record_reverify_idle_
    # deferral 写点），守卫三项判据原样适用。
    "reverify-idle-deferred",
)
# 根因行级定位识别（分流判据）：仓库相对路径:行号 形态（如 core/runner.py:123）。
# 覆盖常见源码/配置/文档后缀；判据只要求「能定位到行」，非穷举语言清单——
# 新后缀按需扩充。
_LINE_LEVEL_RE = re.compile(
    r"([\w./@+-]+\.(?:py|tsx?|jsx?|mjs|cjs|go|rs|java|kt|swift|c|cc|cpp|h|hpp"
    r"|cs|rb|php|sh|bash|sql|vue|svelte|css|scss|html|md|json|ya?ml|toml)):([0-9]+)"
)
# bugs[].severity 自由词表 → code-fix 模板三档（与 dashboard severity_map 同向）
_SEVERITY_MAP = {
    "critical": "critical", "high": "major", "major": "major",
    "medium": "major", "minor": "minor", "low": "minor",
}


def parse_line_level(text) -> tuple:
    """从根因/位置文本解析 (file, line) 行级定位；无行级返回 ("", None)。"""
    if not isinstance(text, str) or not text:
        return "", None
    m = _LINE_LEVEL_RE.search(text)
    if not m:
        return "", None
    try:
        return m.group(1), int(m.group(2))
    except ValueError:
        return "", None


def load_judge_bugs(pipeline, spec_name) -> list:
    """读取验证裁决产物 ``bugs[]``（verifier/judge 结果文件），不可用返回 []。

    复用 report_gate 的 primary 路径解析与 spec 戳门（escalation.
    _judge_bugs_declare_env 同款先例）：仅采信 status=bug-found 的验证裁决
    车道产物，防 implementer/旧轮残留被误当本轮根因。读取失败按无根因
    处理（items 退化为场景 ID+影响面，分流判据按不满足保守回落）。
    """
    from core.pm_engine.verification.report_gate import (
        verifier_stamp_gate,
        verify_progress_result_paths,
    )

    primary, _shared = verify_progress_result_paths(pipeline, spec_name)
    if not primary.exists():
        return []
    try:
        data = json.loads(primary.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, RecursionError):
        return []
    if not isinstance(data, dict):
        return []
    ok, _reason = verifier_stamp_gate(data, spec_name, require_verifier_role=False)
    if not ok:
        return []
    if data.get("status") != "bug-found":
        return []
    bugs = data.get("bugs")
    if not isinstance(bugs, list):
        return []
    return [b for b in bugs if isinstance(b, dict)]


def _bug_for_scenario(bugs: list, sid: str):
    """按 scenario_ids 关联取首个匹配 bug；未命中返回 None。"""
    for bug in bugs:
        ids = bug.get("scenario_ids")
        if isinstance(ids, list) and str(sid) in {str(i) for i in ids}:
            return bug
    return None


def _report_scenario_map(pipeline, spec_name) -> dict:
    """report.json 场景映射（scenario_id → dict），不可读返回 {}。

    judge 增强后的场景条目带 attribution（逐场景归因文本），是 bugs[]
    root_cause 缺席时的根因兜底面（同一 judge 结论的两个落点）。
    """
    from core.verdict_check import load_report

    report = load_report(pipeline._context.project_root, spec_name)
    if not isinstance(report, dict):
        return {}
    out: dict = {}
    for sc in report.get("scenarios") or []:
        if isinstance(sc, dict):
            sid = str(sc.get("scenario_id") or sc.get("id") or "")
            if sid:
                out[sid] = sc
    return out


def _scenario_root_cause(bug: dict, scenario: dict) -> str:
    """单场景根因说明：bugs[].root_cause 优先，report 场景 attribution 兜底。"""
    rc = str(bug.get("root_cause") or "").strip()
    if rc:
        return rc
    return str(scenario.get("attribution") or "").strip()


def build_fastlane_items(pipeline, spec_name, failed_ids: list,
                         affected_files=None) -> list:
    """失败场景 → code-fix items 转单（evo-fix-fastlane-items-dispatch 1.2）。

    映射约定（键名严格按 prompt_builder._CODE_FIX_ITEM_FIELDS 白名单）：
    - 场景 ID → item_id
    - 涉及文件 → file（bug 行级定位文件优先，judge 影响面兜底仅限唯一失败
      场景；多场景 file 留空，完整影响面清单随 description 携带）
    - 根因行号 → line（自 bugs[].location / root_cause 行级定位解析，无行级省略）
    - 根因说明 → description（bugs[].root_cause 优先，场景 attribution 兜底，
      拼接 bug 描述与证据）
    severity/category/title/suggestion 按产物缺省填充；None/空值键整键剔除
    （与 prompt_builder 序列化的 None 剔除同语义，且不注入噪声键）。
    MUST NOT 使用白名单外键名：序列化时整键剔除、注入被静默架空。
    """
    affected = [str(f) for f in (affected_files or []) if f]
    bugs = load_judge_bugs(pipeline, spec_name)
    scenarios = _report_scenario_map(pipeline, spec_name)
    items: list = []
    for sid in failed_ids:
        sid = str(sid)
        if not sid:
            continue
        bug = _bug_for_scenario(bugs, sid) or {}
        scenario = scenarios.get(sid) or {}
        root_cause = _scenario_root_cause(bug, scenario)
        file, line = parse_line_level(bug.get("location"))
        if not line:
            file, line = parse_line_level(root_cause)
        # 行级定位文件与影响面同口径校验（code-review a715eb7c0c3a）：
        # _LINE_LEVEL_RE 文件段字符类含 . 与 /，可提取出 core/../../x.py
        # 穿越段或绝对路径形态——与 extract_affected_files 同一 LLM 产出
        # 信任边界，注入 item["file"] 前过 _affected_path_reject_reason，
        # 不合法置空 + WARNING 留痕（file 退化为下方影响面兜底/留空；
        # line 同步清零——行号隶属该被丢弃路径，保留会让影响面兜底文件
        # 携带错位行号组成伪定位注入 code-fix）。judge 未给行级定位时 file
        # 为空串属常见正常形态，先判空跳过校验（code-review item e4934d4f7e7e）：
        # 空路径不算「不合法已丢弃」，不打误导排障方向的 WARNING。
        if file:
            _reject = _affected_path_reject_reason(file)
            if _reject:
                pipeline._context.logger.warning(
                    "pm_engine",
                    f"fastlane 行级定位文件不合法已丢弃（{_reject}）: {file}",
                )
                file = ""
                line = None
        description_parts = []
        if not file:
            # 影响面文件与失败场景无位置对应关系（code-review 5084894b255d）：
            # 仅唯一失败场景可安全共享 affected[0]（单场景归并影响面）；多场景
            # 时放弃按位对位猜测——数量巧合相等≠顺序/归属一致，file 留空、
            # 由 description 携带完整影响面清单，避免给 code-fix 注入伪定位。
            if len(failed_ids) == 1 and affected:
                file = affected[0]
            elif affected:
                description_parts.append("影响面：" + "、".join(affected))
        if root_cause:
            description_parts.append(f"根因：{root_cause}")
        bug_desc = str(bug.get("description") or "").strip()
        if bug_desc:
            description_parts.append(f"描述：{bug_desc}")
        evidence = bug.get("evidence")
        if evidence is not None and not isinstance(evidence, (str, int, float)):
            try:
                evidence = json.dumps(evidence, ensure_ascii=False)
            except (TypeError, ValueError):
                evidence = str(evidence)
        evidence = str(evidence or "").strip()
        if evidence:
            description_parts.append(f"证据：{evidence}")
        severity_raw = str(bug.get("severity") or "").strip().lower()
        suggestion = str(bug.get("suggestion") or "").strip()
        item = {
            "item_id": sid,
            "file": file or "",
            "line": line,
            "severity": _SEVERITY_MAP.get(severity_raw, severity_raw) or "major",
            "category": "product-bug",
            "title": (
                str(bug.get("title") or "").strip()
                or f"验证失败场景 {sid} 定向修复"
            ),
            "description": "\n".join(description_parts),
            "suggestion": suggestion,
        }
        items.append(
            {k: v for k, v in item.items() if v is not None and v != ""}
        )
    return items


def union_subset_ids(ctx, spec_name, failed_ids: list) -> list:
    """多失败场景的子集重验场景集：逐场景 subset_scenario_ids 并集（保序）。

    add-token-budget-escalation-tiers 3.2：预算近满收敛复验通道复用的公开
    入口（subset_scenario_ids 签名为单 failed_id，预算通道天然多失败场景，
    逐场景计算取并集）。fastlane 原闸门（失败场景数=1 / 影响面≤3 文件 /
    无争议）不约束本入口——预算触发通道独立判定；场景定义不可读时退化为
    仅失败场景集（既有退化口径不变）。
    """
    try:
        from core.verify_engine.scenarios import load_scenarios

        scenarios_path = (
            _verify_dir(ctx.project_root, spec_name) / "test_scenarios.json"
        )
        scenarios = load_scenarios(scenarios_path) if scenarios_path.exists() else []
        subset: list = []
        seen: set = set()
        for fid in failed_ids:
            for sid in subset_scenario_ids(scenarios, fid):
                if sid not in seen:
                    seen.add(sid)
                    subset.append(sid)
        return subset or list(failed_ids)
    except Exception as e:  # 场景定义不可读：退化为仅失败场景集
        ctx.logger.warning(
            "pm_engine",
            f"fastlane 子集计算退化 '{spec_name}'（仅失败场景集）: {e!r}",
        )
        return list(failed_ids)


def evaluate_pre_freeze_diversion(pipeline, spec_name) -> dict:
    """冻结前分流形态判定（design：失败场景数 ≤3 且 judge 根因行级定位）。

    判据逐场景评估：每个失败场景都有非空根因说明且能解析出行级定位
    （文件:行号；bugs[].location / root_cause 优先，场景 attribution 兜底）。
    任一场景缺根因或缺行级 → 不满足（分流是修复优化通道，证据缺失宁可按
    原闸门冻结，与 minor-defect 条件②的保守方向一致）。

    Returns:
        {"matched", "failed_ids", "items", "subset_ids", "reasons"}
        不产生任何状态变更。
    """
    ctx = pipeline._context
    failed_ids = [str(s) for s in pipeline._failed_scenario_ids(spec_name) if s]
    reasons: list = []
    if not (0 < len(failed_ids) <= FASTLANE_DIVERSION_MAX_FAILED_SCENARIOS):
        if not failed_ids:
            # 0 个失败场景是低于下限、非超出上限（code-review item
            # bc2d0cf676d3）：文案分方向，避免审计误判为场景过多。
            reasons.append("无失败场景，分流形态不适用")
        else:
            reasons.append(
                f"失败场景数 {len(failed_ids)} 超出分流形态阈值"
                f"（1–{FASTLANE_DIVERSION_MAX_FAILED_SCENARIOS}）"
            )
        return {
            "matched": False, "failed_ids": failed_ids,
            "items": [], "subset_ids": [], "reasons": reasons,
        }
    bugs = load_judge_bugs(pipeline, spec_name)
    scenarios = _report_scenario_map(pipeline, spec_name)
    matched = True
    for sid in failed_ids:
        bug = _bug_for_scenario(bugs, sid) or {}
        scenario = scenarios.get(sid) or {}
        root_cause = _scenario_root_cause(bug, scenario)
        _file, line = parse_line_level(bug.get("location"))
        if not line:
            _file, line = parse_line_level(root_cause)
        # 行级定位 file 形态与 items 构造同口径（code-review item
        # ef8d0a74013a）：build_fastlane_items 对含 .. 路径段或绝对路径
        # 形态的 file 会连 file/line 一并清空，门若只判 line 非空即放行
        # 分流，实际派发的 code-fix item 缺 file/line，定向修复退化按
        # 描述修复白耗预算——复用 _affected_path_reject_reason，file
        # 不合法视为「无行级定位」不满足分流形态（保守回落原闸门冻结）。
        if _affected_path_reject_reason(_file):
            line = None
        if not root_cause or not line:
            matched = False
            reasons.append(
                f"场景 {sid} 根因非行级定位"
                f"（root_cause={'有' if root_cause else '缺'}，"
                f"行级定位={'有' if line else '缺'}）"
            )
    items = build_fastlane_items(pipeline, spec_name, failed_ids)
    return {
        "matched": matched,
        "failed_ids": failed_ids,
        "items": items,
        "subset_ids": union_subset_ids(ctx, spec_name, failed_ids),
        "reasons": reasons or ["形态满足：失败场景数 ≤3 且根因行级定位"],
    }


def _minor_defect_lane_handled_current_event(pipeline, spec_name,
                                             failed_ids: list) -> bool:
    """本失败事件是否已由 minor-defect 承接派发过 code-fix（承接/分流互斥）。

    判据：最近一次 fastlane 判定记录为承接失败回落（stage ∈ dispatch-failed/
    streak-circuit-break、eligible=True）且其 failed_id 落在当前失败场景集内
    ——同一失败事件已被承接处置过一轮 code-fix，分流 MUST NOT 重复派发
    （spec Scenario「承接已处置事件不重复分流」，双派发会白烧修复预算）。
    判定记录缺失 / stage 不符 / failed_id 不在当前集（历史事件残留）时返回
    False（不互斥）；failed_id 键缺失（无法证明是本事件，如 streak-circuit-
    break 写点不带该键）亦返回 False（code-review item c06d6c933deb）；
    读取失败按不互斥 fail-open（分流判据本身已收窄触发面）。
    """
    path = fastlane_decision_path(pipeline._context.project_root, spec_name)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return False
    if not isinstance(record, dict):
        return False
    if record.get("eligible") is not True:
        return False
    if record.get("stage") not in _MINOR_DEFECT_FALLBACK_STAGES:
        return False
    rid = record.get("failed_id")
    # code-review item c06d6c933deb：failed_id 键缺失（如 streak-circuit-break
    # 写点不带该键）按「无法证明是本事件」返回 False（不互斥）——原 rid 非空
    # 短路会把无键记录判成已处置，与 docstring 三项豁免声明相反；车道熔断的
    # 分流拦截由守卫二兜底，判定记录 stage 语义不再失真。
    if rid is None or str(rid) not in {str(s) for s in failed_ids}:
        return False
    return True


def dispatch_pre_freeze_fastlane(pipeline, spec_name) -> dict:
    """冻结前定向修复分流派发（evo-fix-fastlane-items-dispatch 2.1/2.3）。

    升级闸门（MAX_VERIFY_FAIL_ROUNDS 冻结）处理 bug-found 事件前由
    family._do_spec_bug_found 调用：形态匹配（失败场景数 ≤3 且 judge 根因
    行级定位）且本失败事件未经 minor-defect 承接派发处置 → 先派一轮
    code-fix 定向修复（items 转单见 build_fastlane_items）+ 子集重验；
    收敛则本事件就地收口（冻结闸门不介入，verified 收口清零计数），仍失败
    由调用方沿既有 bump_counters 单点递增后按原阈值冻结/打回。

    记账纪律（单一写点约定）：本函数失败回落 MUST NOT 递增
    ``_verify_fail_rounds``（family 回落路径单点递增），MUST NOT 经
    ``_bump_fail_streak`` 记车道 streak——分流不属 minor-defect 承接车道，
    误记会污染承接熔断语义（见 dispatch_minor_defect_fastlane 内
    _bump_fail_streak 注释的单一写点约定，code-review item 96cd9f5a32d2）。
    例外：派发前连通预检顺延（``_is_connectivity_preflight_deferral`` 命中，
    infra 瞬断）不计为定向修复失败，以独立 stage 留痕区分归因后同样回落
    闸门路径（与 minor-defect 承接车道同款豁免形态，见
    _record_pre_freeze_preflight_deferral 注释）。

    与在途 fix-verify-loop-convergence 的路由互斥（2.3）：该 SPEC 现为孤儿
    在途（STATE 无条目不派发，MERGE-NOTES.md 硬依赖），其「验证失败打回
    闸门」落地后与本分流同处 bug-found 路由面——同一失败事件只走一条路由：
    其打回闸门命中的事件 MUST NOT 再进入本分流。当前路由仲裁点唯一（下方
    承接互斥守卫 + 车道熔断守卫）；该 SPEC 落地时 MUST 在同一路由判定点
    登记其打回事件标记（如判定记录 stage 扩展），避免双触发。

    Returns:
        {"dispatched": bool, "converged": bool, "matched": bool, "reason": str}
        调用方（family）仅消费 converged：True 表示分流修复已收口本事件，
        不再递增冻结预算；False（含未派发/派发失败/重验未收敛）一律回落
        既有闸门路径。
    """
    ctx = pipeline._context
    sm = ctx.state_machine
    shape = evaluate_pre_freeze_diversion(pipeline, spec_name)
    if not shape.get("matched"):
        record_decision(pipeline, spec_name, {
            "eligible": False,
            "path": "full-round",
            "stage": "pre-freeze-skipped",
            "reason": "；".join(shape.get("reasons") or ["形态不满足"]),
        })
        return {
            "dispatched": False, "converged": False, "matched": False,
            "reason": "；".join(shape.get("reasons") or ["形态不满足"]),
        }
    failed_ids = shape["failed_ids"]
    # 路由互斥守卫一（2.3）：本失败事件已由 minor-defect 承接派发处置过
    # （承接失败回落记录 + 同 failed_id）→ 不重复分流，按既有记账路径推进
    # 冻结计数（spec Scenario「承接已处置事件不重复分流」）。
    if _minor_defect_lane_handled_current_event(pipeline, spec_name, failed_ids):
        reason = (
            "本失败事件已由 minor-defect fastlane 承接派发处置，"
            "不重复进入冻结前分流（承接/分流互斥）"
        )
        record_decision(pipeline, spec_name, {
            "eligible": False,
            "path": "full-round",
            "stage": "pre-freeze-skipped-handled",
            "reason": reason,
            "failed_id": failed_ids[0] if failed_ids else None,
        })
        return {"dispatched": False, "converged": False, "matched": True,
                "reason": reason}
    # 路由互斥守卫二：车道熔断（连续 FASTLANE_MAX_CONSECUTIVE_FAILURES 次
    # fastlane 修复失败）期间不分流——同一 code-fix 载具已连续打转，再派
    # 只会白烧修复预算，直接按既有闸门路径推进冻结计数。阈值前置 STATE
    # 读取比照 _bump_fail_streak 的降档范式（code-review item 4c55e099fa58）：
    # IO 失败按 streak=0 fail-open 到既有闸门路径，WARNING 留痕不阻断。
    try:
        entry = sm.read_one(spec_name) or {}
    except Exception as e:
        entry = {}
        ctx.logger.warning(
            "pm_engine",
            f"'{spec_name}' 冻结前分流熔断阈值前置 STATE 读取失败"
            f"（按 streak=0 降档，fail-open 到既有闸门路径）: "
            f"{type(e).__name__}: {e}",
        )
    try:
        streak = int(entry.get(FASTLANE_STREAK_FIELD, 0) or 0)
    except (TypeError, ValueError, OverflowError):
        streak = 0
    if streak >= FASTLANE_MAX_CONSECUTIVE_FAILURES:
        reason = (
            f"fastlane 车道熔断中（连续 {streak} 次失败），"
            "不进入冻结前分流，按既有闸门路径推进"
        )
        record_decision(pipeline, spec_name, {
            "eligible": False,
            "path": "full-round",
            "stage": "pre-freeze-skipped-circuit-break",
            "reason": reason,
            "streak": streak,
        })
        return {"dispatched": False, "converged": False, "matched": True,
                "reason": reason}

    items = shape["items"]
    detail = {
        "items": items,
        "has_failed_scenarios": True,
        "dispatch_source": "pre-freeze-diversion",
    }
    # 随单附指纹（evo-add-repair-claim-fingerprint-gate 1.1，与 minor-defect
    # 承接同款）：STATE 派单指纹注入 code-fix 申报自检；无基线置 null 不阻断。
    from core.pm_engine.verification.repair_claim_gate import (
        dispatch_fingerprint_detail,
    )

    detail.update(dispatch_fingerprint_detail(sm, spec_name))
    # run_id 前缀区分分流载具（与 minor-defect 承接的 code-fix-fastlane- 并列）
    run_id = f"code-fix-prefreeze-{spec_name}-{uuid.uuid4().hex[:6]}-{int(time.time())}"
    ctx.logger.info(
        "pm_engine",
        f"冻结前分流 '{spec_name}': 派发 code-fix 定向修复 run {run_id}"
        f"（失败场景={failed_ids}，items={len(items)} 条）",
    )
    try:
        _execute_agent = ctx.agent_runner._execute_agent
    except AttributeError as e:
        # 接线故障（对齐 minor-defect 承接同款口径）：ERROR 留痕后回落既有
        # 闸门路径，不递增任何计数器（family 回落路径单点记账）。判定记录
        # 与同函数其余回落分支同落盘（code-review af7452b5d571）：曾尝试
        # 分流但因接线故障回落须留审计痕迹，不脱离判定文件数据面。
        ctx.logger.error(
            "pm_engine",
            f"冻结前分流接线故障 '{spec_name}': ctx.agent_runner 不可用（{e!r}）"
            "——回落既有闸门路径，请检查 PipelineContext.agent_runner 绑定",
        )
        record_decision(pipeline, spec_name, {
            "eligible": True,
            "path": "full-round",
            "stage": "pre-freeze-failed",
            "reason": f"冻结前分流接线故障: {e!r}（回落闸门路径）",
            "failed_id": failed_ids[0] if failed_ids else None,
        })
        return {"dispatched": False, "converged": False, "matched": True,
                "reason": f"接线故障: {e!r}"}

    def _record_pre_freeze_preflight_deferral(error_text: str) -> dict:
        # 派发前连通预检顺延（网关瞬断/日网络窗）≠ code-fix 定向修复失败：
        # 进程从未启动、修复从未发生。与 minor-defect 承接车道同款判别与豁免
        # 形态（_record_preflight_deferral，code-review item 6f480588344c 的
        # 分流侧同构补漏）：命中时不递增任何计数器（本分流本就无计数写点，
        # _verify_fail_rounds 仍由 family._do_spec_bug_found 回落路径单点
        # 记账），WARNING 留痕区分归因后回落既有闸门路径。
        ctx.logger.warning(
            "pm_engine",
            f"冻结前分流 '{spec_name}' 派发被连通预检顺延（infra 瞬断，"
            f"非定向修复失败，回落闸门路径）: {error_text[:200]}",
        )
        record_decision(pipeline, spec_name, {
            "eligible": True,
            "path": "full-round",
            "stage": "pre-freeze-preflight-deferred",
            "reason": (
                "派发前连通预检失败顺延（infra 瞬断，非 code-fix 定向修复"
                "失败）——回落闸门路径"
            ),
            "failed_id": failed_ids[0] if failed_ids else None,
        })
        return {"dispatched": False, "converged": False, "matched": True,
                "reason": (
                    "派发前连通预检失败顺延（infra 瞬断，不计修复失败）"
                    "——回落闸门路径"
                )}
    try:
        fix_result = _execute_agent(spec_name, "code-fix", run_id, detail=detail)
    except Exception as e:
        # 预检顺延形态前置判别（infra 瞬断不计修复失败，与 minor-defect 承接
        # 车道同款，见 _record_pre_freeze_preflight_deferral）。正常 runner
        # 路径该异常已被 catch-all 转为失败结果返回，此分支命中属兜底
        # （异常直抛路径），判别口径与结果分支一致。
        if _is_connectivity_preflight_deferral(str(e)):
            return _record_pre_freeze_preflight_deferral(str(e))
        record_decision(pipeline, spec_name, {
            "eligible": True,
            "path": "full-round",
            "stage": "pre-freeze-failed",
            "reason": f"code-fix 定向修复派发异常: {e!r}（回落闸门路径）",
            "fix_run_id": run_id,
            "failed_id": failed_ids[0] if failed_ids else None,
        })
        return {"dispatched": False, "converged": False, "matched": True,
                "reason": f"code-fix 定向修复派发异常: {e!r}"}
    if not getattr(fix_result, "success", False):
        _dispatch_error = str(getattr(fix_result, "error", "") or "")
        if _is_connectivity_preflight_deferral(_dispatch_error):
            return _record_pre_freeze_preflight_deferral(_dispatch_error)
        record_decision(pipeline, spec_name, {
            "eligible": True,
            "path": "full-round",
            "stage": "pre-freeze-failed",
            "reason": (
                f"code-fix 定向修复失败: {getattr(fix_result, 'error', '')!r}"
                "（回落闸门路径）"
            ),
            "fix_run_id": run_id,
            "failed_id": failed_ids[0] if failed_ids else None,
        })
        return {"dispatched": False, "converged": False, "matched": True,
                "reason": f"code-fix 定向修复失败: {getattr(fix_result, 'error', '')!r}"}

    def _record_pre_freeze_failure(reason: str) -> dict:
        # 分流失败回落：只留痕、不递增任何计数器——_verify_fail_rounds 由
        # family._do_spec_bug_found 的 bump_counters 单点递增（单一写点约定），
        # _fastlane_fail_streak 是 minor-defect 车道私有字段、禁碰。
        record_decision(pipeline, spec_name, {
            "eligible": True,
            "path": "full-round",
            "stage": "pre-freeze-failed",
            "reason": reason,
            "fix_run_id": run_id,
            "subset_ids": shape["subset_ids"],
        })
        return {"dispatched": False, "converged": False, "matched": True,
                "reason": reason}

    return _fastlane_reverify_and_converge(
        pipeline, spec_name,
        run_id=run_id, subset_ids=shape["subset_ids"],
        record_failure=_record_pre_freeze_failure,
        # failed_id 透传（code-review item f666adbe31a1）：与 minor-defect
        # 承接同款，收敛段异常抛穿前补写的承接处置记录携带本事件对账键。
        failed_id=failed_ids[0] if failed_ids else None,
    )
