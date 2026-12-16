"""core.pm_engine.verification.report_gate — 裁决读取与验证报告闸门（refactor-verification-module D2）。

从 VerificationPipeline 摘出的裁决读取 / 验证报告产物闸门 / 完成度门禁方法。
纯结构搬移，零行为变化（spec「拆分零行为变化」）。

本模块 MUST NOT `import _legacy`（D2b 规则 1：门面依赖以显式 `pipeline` 参数注入）。

模块级函数首参为 `pipeline`（VerificationPipeline 实例）—— `_context.logger` /
`_context.project_root` / `_context.state_machine` 等门面依赖经实例访问，实例
属性打桩不被绕过（D2b 规则 2：VerificationPipeline 内部调用点 MUST 保持
`self.<方法名>` 形式，本模块内在兄弟函数间也一律经 `pipeline.<方法名>` 或直接
模块级调用）。
"""

import json
import re
import threading
from pathlib import Path

# 裁决 status 白名单单源在 core.agent_runner.prompt_builder：verifier 裁决与
# planner 裁决共用同一状态集，PLANNER 前缀系历史命名，verifier 增删 status
# 亦改彼处（常量定义处有声明），本模块不另立词表。
from core.agent_runner.prompt_builder import PLANNER_RESULT_STATUS_WHITELIST
from core.verify_engine.path_safety import safe_component

# run/attempt id 内嵌 epoch 口径单源（code-review item b90d63ed2e83，收编
# legacy._RUN_ID_EPOCH_PATTERN 字面重复，同 fastlane.VERIFIED_RESET_FIELDS
# 跨模块收编先例）：id 形如 ``<run>-<epoch>-a<n>``，内嵌 epoch 即本轮
# attempt 启动时刻（≈ 派发时刻）。两处消费同一 run_id 形态契约且语义强
# 耦合——本模块 _verifier_result_is_stale 以它判残留新鲜度，
# legacy._verify_dispatch_epoch 以它解析本轮派发时刻作 report 保全判据——
# 口径演进（如 run_id 形态扩展）只改本处，防两侧解析静默漂移。
RUN_ID_EPOCH_PATTERN = re.compile(r"-(\d{10,})-a\d+$")

# run_id 不可解析退化路径的进程内轻量计数（code-review item 638026c528c1）：
# 同一 spec 连续命中该退化路径达阈值时，留痕日志 WARNING→ERROR 升级——
# 格式漂移长期静默借用兼容豁免时不再只有单条 WARNING 可见。仅进程内存活、
# 不落盘、零持久化状态文件；run_id 恢复可解析即清零。容量上限见
# _RUN_ID_UNPARSABLE_DEGRADE_MAX_ENTRIES：spec 归档/删除/改名后其条目无人
# pop，超上限按 dict 插入序淘汰最旧条目，防长期运行单调增长
# （code-review item 6aa5248645e3）。
_RUN_ID_UNPARSABLE_DEGRADE_COUNTS: dict = {}
_RUN_ID_UNPARSABLE_ESCALATE_THRESHOLD = 3
_RUN_ID_UNPARSABLE_DEGRADE_MAX_ENTRIES = 256
# 并发防护（code-review item 5e90c28345a7）：同进程可并发跑多个验证轮，
# 淘汰 / 自增 / 清零均变异本 dict，淘汰循环的 next(iter()) 与 pop 在并发
# 插入下可抛 RuntimeError/KeyError，并沿裁决读取链穿透成整轮回滚——
# 全部变异段收口到本锁。锁粒度只包 dict 变异，不包留痕日志与裁决逻辑；
# 容量上限是防无界增长的软约束，淘汰失败无害（最坏多留几条过期条目）。
_RUN_ID_UNPARSABLE_DEGRADE_LOCK = threading.Lock()


class VerdictReadResult:
    """verdict 结果文件读取三态结果（fix-verdict-read-failclosed D4）。

    - ok=True  → status 为白名单内合法裁决（verified/bug-found/plan-ready/
      scenario-repaired）。
    - ok=False → 结果文件**不可读**（missing/parse/io-error/unknown-status/
      foreign-stamp/foreign-role/not-produced——not-produced 为
      fix-verify-verdict-run-attribution D2 分支②：文件仍为派发预写戳
      原样，本轮未产出裁决），reason 归因、detail 附解析错误原文。不可读
      **绝不**等价于 verified——历史 add-verify-contract-autodraft 事故：
      summary 裸换行致非法 JSON → 读侧按 None 处理 → else 分支 → verified
      → done → auto-push。

    ``data``：可选，成功读取时随行携带首次解析的 JSON 内容（缺省 None），
    供调用方的陈旧复核等下游判据复用首次解析内容（单次读取贯穿戳校验与
    采信口径，见 ``_read_verifier_result`` 的 data 参数说明）。
    """

    __slots__ = ("status", "reason", "detail", "data")

    def __init__(self, status=None, reason: str = "", detail: str = "",
                 data=None):
        self.status = status
        self.reason = reason
        self.detail = detail
        self.data = data

    @property
    def ok(self) -> bool:
        return self.status is not None

    @classmethod
    def success(cls, status: str, data=None) -> "VerdictReadResult":
        return cls(status=status, data=data)

    @classmethod
    def failure(cls, reason: str, detail: str) -> "VerdictReadResult":
        return cls(status=None, reason=reason, detail=detail)

    def __repr__(self):
        if self.ok:
            return f"<VerdictReadResult ok status={self.status}>"
        return f"<VerdictReadResult unreadable reason={self.reason} " f"detail={self.detail!r}>"


def _read_verify_report(pipeline, spec_name: str) -> dict:
    """读取 verify-progress/<spec>/report.json（尽力解析，失败返回空 dict）。

    哨兵差异（fix-code-review）：本函数失败返回 {}（空 dict 哨兵），而同一
    report.json 经 core.verdict_check.load_report 读取时失败返回 None（None
    哨兵）——同一产物两套读取器并存、判空口径不同，新增消费点须按各自哨兵
    取用（`if not report` 对 {} / None 双兼容，`is None` / `== {}` 判定互不
    兼容）。本函数消费方：infra_classify._scenario_classification_distribution
    / _failed_scenario_ids（经 pipeline 门面）；load_report 消费方：
    escalation._env_whitewash_gate 等。
    """
    # 净化读侧（code-review item f3c1a9650caf）：与写侧 _save_report 及本模块
    # verify_progress_dir 单源同口径，病理形态 spec_name 时不再落到未净化目录。
    path = verify_progress_dir(pipeline, spec_name) / "report.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:
        # 哨兵语义不变（仍返回空 dict），但失败留 WARNING 痕，与同文件其余
        # 读取器（_read_verifier_result/_read_shared_result）的可观测口径
        # 一致——瞬时读错误时消费方拿到空分布/空失败清单仍有排障线索
        # （code-review item 248a9afad6af）。
        pipeline._context.logger.warning(
            "pm_engine",
            f"Failed to read verify report (best-effort): path={path}, err={e}",
        )
        return {}


def _ensure_verification_report(pipeline, spec_name: str) -> str | None:
    """验证报告产物闸门（add-verify-report-gate）。

    在验证裁决采纳处（verified / bug-found 即将推进）调用：校验
    spec/changes/<spec>/verification-report.md 存在；缺失时由框架从
    结构化数据确定性合成（不重跑验证、不覆盖既有文件）并发人工升级告警；
    结构化数据也不可用时 fail-closed。

    返回 None 表示放行（报告已存在或合成成功）；返回非空字符串为阻断原因，
    调用方须阻止状态推进并把原因写入 error 字段。

    evo-verification-report-closeout-single-commit：注入场景段渲染回调——
    闸门放行的单次提交同时含报告本体与「本轮场景集变更」小节，采纳流程内
    报告相关提交由两次收敛至多一次；pipeline._apply_verified / _apply_bug_found
    与 legacy 两个采纳调用点共用本函数，注入一处即全覆盖。末尾渲染点
    （pipeline 采纳尾段）保留为兜底，报告已含小节标题时按幂等判定零成本跳过。
    """
    from core.verify_report import ensure_verification_report

    def _render_scenario_section_pre_commit() -> None:
        # 函数内延迟导入为本包防循环导入惯例（本模块禁顶层 import 包内兄弟
        # 模块）；渲染函数自身已兜渲染/入库异常（仅 WARNING、不阻断），此处
        # 不再额外包装——闸门放行结论只由报告闸门数据决定。
        from core.pm_engine.verification.scenario_gate import (
            _render_scenario_change_section_to_report,
        )

        _render_scenario_change_section_to_report(pipeline, spec_name)

    try:
        result = ensure_verification_report(
            pipeline._context.project_root,
            spec_name,
            logger=pipeline._context.logger,
            pre_commit=_render_scenario_section_pre_commit,
        )
    except Exception as e:
        # 合成器自身异常等同数据不可用：fail-closed，不凭空放行
        return f"验证报告缺失且无法合成：闸门异常 {e}"
    if result.get("ok"):
        return None
    return result.get("error") or "验证报告缺失且无法合成"


def _check_verification_gate(pipeline, spec_name: str) -> str | None:
    """验证完成度放行闸门（verification-completion-gate）。

    返回 None 表示门禁通过；返回非空字符串表示未完成原因，调用方据此拦截并
    把原因写入 error 字段供人工裁决。

    现行生产门位（同一函数被三处复用，结论口径一致；调用点按符号锚定，
    不写行号——行号随重构会漂移，排障时按符号 grep 定位）：
    - testing→verified 晋级前核对：pipeline._apply_verified 与 legacy 车道
      _run_legacy_verification（verified 采纳分支）在 transition(spec_name,
      "verified") 之前调用——即 D6 进度核对，done>=total 才放行晋级。
    - verified→done 放行：engine._on_spec_verified 在推送 done 前调用，
      未完成时走 D7 逃生门回退 testing 重验。
    （历史上该门曾仅挂 verified→done，门位描述按此更新，避免排障按旧文案找错
    阻断位置。）

    判定规则：
    - 无进度文件（.fenix/verify-progress/<spec>.json 缺失）→ 放行
      （验证流程未启动，维持原推进路径，不影响存量 spec）。
    - 进度文件存在但解析失败 / 字段缺失 / done < total → 阻断，
      返回「验证未完成：done/total（+最近 current）」。
    - 非 corrupt 的 total=0 → 阻断并单独归因「验证场景集为空」（item
      19339e4ad729）：与损坏/未完成文案区分，人工裁决可直接定位规划侧
      空场景集问题而非进度文件损坏。
    - done == total → 放行。
    """
    # fix-deferred-findings CYC-1：parse_verify_progress 已迁中性模块
    # core.signals（pm_engine 侧不再反向 import dashboard.data）
    from core.signals import parse_verify_progress

    vp = parse_verify_progress(pipeline._context.project_root, spec_name)
    if not vp.get("exists"):
        return None
    total = vp.get("total") or 0
    done = vp.get("done") or 0
    if vp.get("error") == "corrupt" or done < total:
        current = vp.get("current") or ""
        tail = f"（当前：{current}）" if current else ""
        return f"验证未完成：{done}/{total}{tail}"
    if total <= 0:
        # 非 corrupt 的 total=0 单独归因「场景集为空」（code-review item
        # 19339e4ad729）：不再与损坏/未完成共用「验证未完成：0/0」文案，
        # 人工裁决可直接定位规划侧空场景集问题而非进度文件损坏。阻断方向
        # 不变（fail-closed，零场景不应推进 verified；同 verdict_check
        # 「0/0 空场景表不得判 verified」的既有 fail-closed 先例）。
        return "验证场景集为空：total=0（规划侧未生成场景，非进度文件损坏）"
    if done > total:
        # 进度文件计数异常（场景集缩小后计数残留、半新半旧的写交叉）——
        # 异常计数本身说明进度文件不可信，不与正常完成同走静默放行路径：
        # WARNING 留痕 + 按未完成阻断（code-review item f146475ac4fa）。
        pipeline._context.logger.warning(
            "pm_engine",
            f"验证进度计数异常 '{spec_name}': done({done}) > total({total})，"
            f"进度文件不可信——按未完成阻断",
        )
        return f"验证进度计数异常：done({done}) > total({total})"
    return None


def _is_verifier_dispatch_stamp(data, spec_name: str) -> bool:
    """内容是否为派发侧预写归属戳（fix-verify-verdict-run-attribution D1/D2）。

    判据（queue.py ``_prewrite_verifier_dispatch_stamp`` 预写的三键形态）：
    ``role == "verifier"`` 且 ``status == "dispatched"`` 且 spec 戳与当前
    spec 一致。spec 戳不符的同形态文件属**其它 spec 的派发残留**（落 D2
    分支③陈旧/异归属处置），不作本轮「未产出裁决」判定。

    非对象内容一律 False（交由调用方既有 fail-closed 读取器归因）。
    """
    return (
        isinstance(data, dict)
        and data.get("role") == "verifier"
        and data.get("status") == "dispatched"
        and data.get("spec") == spec_name
    )


# 公开别名（跨模块消费走公开名，同 verify_progress_result_paths 先例）
is_verifier_dispatch_stamp = _is_verifier_dispatch_stamp


def _verifier_stamp_gate(data, spec_name: str, require_verifier_role: bool) -> tuple:
    """role/spec 戳校验唯一实现（evo-verifier-result-single-source R1）。

    fix-code-review DRY：``_verifier_result_is_stale`` 与
    ``_read_shared_result`` 原各自内联同一条规则（role 必须为 verifier、
    spec 戳非空时须为字符串且与当前 spec 一致——非空非字符串形态漂移亦判
    foreign-stamp，item f3f1545f431b），收敛到本助手后规则演进
    （如新增戳字段/放宽容忍）只改此处。返回 (ok, reason)：ok=False 时
    reason ∈ foreign-role（role 缺失或 ≠ verifier，仅
    require_verifier_role=True 时参与判定）/ foreign-stamp（spec 戳不符）；
    失败处置差异（判陈旧 True vs 返回 failure）由调用侧各自表达。
    """
    role = data.get("role") if isinstance(data, dict) else None
    if require_verifier_role and role != "verifier":
        return False, "foreign-role"
    stamped = data.get("spec") if isinstance(data, dict) else None
    if isinstance(stamped, str):
        if stamped and stamped != spec_name:
            return False, "foreign-stamp"
    elif stamped:
        # 非空但非字符串的 spec 戳（形态漂移：数字/列表等）显式判
        # foreign-stamp（code-review item f3f1545f431b）：不再静默豁免依赖
        # 下游 status 白名单/role 门间接兜底；调用侧对 foreign-stamp 已有
        # WARNING 留痕 + fail-closed 处置，合法写侧 spec 戳恒为字符串。
        return False, "foreign-stamp"
    return True, ""


def _verifier_result_is_stale(
    pipeline, result, result_path: Path, spec_name: str, data=None
) -> bool:
    """verifier 结果文件是否不可信（陈旧重放 / 异 spec 残留 / 缺失）。

    `data`：可选，调用方已完成读取并解析时直传首次解析内容（与
    ``_read_verifier_result`` 的 data 参数同款单次读取口径，code-review
    item 4f8399493b45）——跳过二次 read_text，戳校验与不可读判定均作用于
    调用方实际采信的那份内容，消除「复核判定新内容新鲜度、采信旧内容」的
    TOCTOU 错位；缺省 None 保持既有重读行为（独立调用方无先行解析时不变）。

    判据（任一命中即陈旧）：
    - role 闸门仅作用于主树共享回退文件：文件含 role 字段且 ≠ verifier，
      或 role 缺失（旧格式遗留 / implementer 残留）→ 来源不明一律不采信
      （evo-verifier-result-single-source R1：消除 run_id fail-open——旧行为
      在 run_id 不匹配 ``-\\d{10,}-a\\d+$`` 时直接返回 False 不判陈旧，导致
      implementer 残留 status=success 仍被采信判 blocked）。per-spec primary
      是 verifier/judge 的新式写入落点（``_read_verdict`` 对 primary 直接
      采信、不设 role 门），agent 直写的 primary 常缺 role 戳（judge_gate
      快道 D3 同款教训）——role 门套到 primary 会把本轮 verifier 现写的
      合法裁决判成 stale 触发永久重派（2026-09-28
      evo-fix-codefix-rollup-archive-read 死循环实证）；primary 的归属仍由
      spec 戳 + mtime + status 白名单三重护栏兜底（implementer 残留
      status=success 落 unknown-status → blocked，fail-closed 不变）；
    - 结果文件 mtime 早于 run_id 内嵌 epoch 5 秒以上（本轮派发时刻
      之前就未被写过）→ 本轮验证器未曾写回；
    - 文件缺失却宣称成功 → 判定来源不明；
    - 文件 spec 戳与当前 spec 不符 → 其它 spec 的残留。
    role/spec 戳先行校验，不依赖 run_id 可解析（向后兼容）。
    """
    if not result_path.exists():
        return True
    if data is None:
        try:
            data = json.loads(result_path.read_text(encoding="utf-8"))
        # UnicodeDecodeError（非 UTF-8 字节/半截二进制）与 JSON 语法错同属内容
        # 损坏：不可读一律判陈旧（fail-closed），与 pipeline.py 读取点口径对齐。
        # RecursionError（深层嵌套损坏产物）同属不可读，防异常路径打穿读链。
        except (json.JSONDecodeError, OSError, UnicodeDecodeError, RecursionError):
            return True
    if not isinstance(data, dict):
        return True
    # ── role/spec 戳先行（evo-verifier-result-single-source R1）──
    # 消除 run_id fail-open：旧行为在 run_id 不匹配 -\d{10,}-a\d+$
    # 时直接 return False 跳过所有后续校验，implementer 残留 status=success
    # 被错误采信。新版先查 role 与 spec 戳（不依赖 run_id），role≠verifier
    # 或 role 缺失一律返回 True（不采信）。规则唯一实现在
    # _verifier_stamp_gate（fix-code-review DRY），陈旧处置在调用侧表达。
    # role 闸门作用域：仅主树共享回退文件要求 role=verifier（R1 原意针对
    # 「主树共享文件 role≠verifier/缺 role 一律不采信」）；primary 豁免
    # role 门（归属由 spec 戳 + mtime + status 白名单兜底，见函数 docstring）。
    _primary, _shared = _verify_progress_result_paths(pipeline, spec_name)
    try:
        require_role = result_path.resolve() == _shared.resolve()
    except (OSError, RuntimeError):
        # resolve 失败（如父目录被并发删除）或符号链接循环（Python 3.6+
        # non-strict resolve 对 symlink loop 抛 RuntimeError 而非 OSError，
        # 本仓 Python 3.10 实测）→ 无法确认路径归属时按更严的
        # 共享文件口径要求 role=verifier（fail-closed，code-review item
        # c82fa3056ecc）：宽松豁免会让 role 门在异常路径整体失效，与 R1
        # 「共享文件 role≠verifier/缺 role 一律不采信」方向相反。
        require_role = True
    ok, _reason = _verifier_stamp_gate(data, spec_name, require_verifier_role=require_role)
    if not ok:
        return True
    raw_run_id = str(getattr(result, "run_id", "") or "")
    # run_id 经 str(getattr 默认) + or "" 双兜底恒为 str：真值非字符串
    # （契约漂移）也被转成 str，落入下方 run_start is None 降级分支而非在
    # search 处抛 TypeError（code-review item c96289c5273f）；search 无
    # TypeError 路径、\d{10,} 纯数字匹配使 int() 无 ValueError 路径
    # （code-review item 47b679542d23：原 try/except (TypeError, ValueError)
    # 属永不命中的死防御）。
    m = RUN_ID_EPOCH_PATTERN.search(raw_run_id)
    run_start = int(m.group(1)) if m else None
    if run_start is None:
        # run_id 无法解析（格式漂移/非字符串）：mtime 陈旧护栏整体退化为
        # 直通（不判陈旧）。维持既有放行行为不变（向后兼容），但记 WARNING
        # 留痕——避免护栏无声失效无告警，格式漂移时可观测。
        # item 638026c528c1：同一 spec 连续命中该退化路径达阈值时把留痕
        # 升级为 ERROR（仅可观测级别升级，放行行为零变化），格式漂移长期
        # 借用兼容豁免不再静默；run_id 恢复可解析即清零（下方正常路径）。
        # item 6aa5248645e3：插入前按容量上限淘汰最旧条目（dict 保插入序），
        # 防归档 spec 的残留条目无界增长。淘汰与自增同锁收口（item
        # 5e90c28345a7，见锁定义处注释）：并发轮同时变异时 next/pop 会抛
        # RuntimeError/KeyError。
        with _RUN_ID_UNPARSABLE_DEGRADE_LOCK:
            while (
                len(_RUN_ID_UNPARSABLE_DEGRADE_COUNTS)
                >= _RUN_ID_UNPARSABLE_DEGRADE_MAX_ENTRIES
            ):
                _RUN_ID_UNPARSABLE_DEGRADE_COUNTS.pop(
                    next(iter(_RUN_ID_UNPARSABLE_DEGRADE_COUNTS))
                )
            hits = _RUN_ID_UNPARSABLE_DEGRADE_COUNTS.get(spec_name, 0) + 1
            _RUN_ID_UNPARSABLE_DEGRADE_COUNTS[spec_name] = hits
        degrade_msg = (
            f"Verifier result run_id unparsable, mtime stale guard degraded "
            f"to pass-through (consecutive={hits}): path={result_path}, "
            f"run_id='{raw_run_id}'"
        )
        if hits >= _RUN_ID_UNPARSABLE_ESCALATE_THRESHOLD:
            pipeline._context.logger.error("pm_engine", degrade_msg)
        else:
            pipeline._context.logger.warning("pm_engine", degrade_msg)
        return False
    # run_id 恢复可解析即清零：同锁收口（item 5e90c28345a7），与并发轮的
    # 淘汰/自增互斥，防计数丢改。
    with _RUN_ID_UNPARSABLE_DEGRADE_LOCK:
        _RUN_ID_UNPARSABLE_DEGRADE_COUNTS.pop(spec_name, None)
    try:
        if result_path.stat().st_mtime < run_start - 5:
            return True
    except OSError:
        return True
    return False


def _read_verifier_result(
    pipeline, result_path: Path, data=None, role_label: str = "Verifier"
) -> VerdictReadResult:
    """读取 verifier 写入的 .fenix-run-result.json，返回结构化三态结果。

    fix-verdict-read-failclosed（fail-closed 语义反转）：
    结果文件缺失 / 非法 JSON / IO 异常 / status 白名单外一律返回 ok=False 的
    不可读结果（reason ∈ missing / parse / io-error / unknown-status），
    **绝不**返回 None 表示
    「视为 verified」——裁决读不出来 = 按通过放行是历史事故根因
    （add-verify-contract-autodraft：裸换行非法 JSON → None → else 分支
    → verified → done → auto-push）。不可读的处置（重试/blocked）由调用方
    决定，本方法只负责如实归因。

    ok=True 时的 status 取值（词表出处 =
    core.agent_runner.prompt_builder.PLANNER_RESULT_STATUS_WHITELIST，
    PLANNER 前缀系历史命名，verifier 增删 status 亦改彼处）：
    - "verified" 表示全部通过；
    - "bug-found" 表示验证发现 Bug；
    - "plan-ready" 表示 Planner 已生成场景；
    - "scenario-repaired" 表示 judge 原地修复了场景文件（judge-scenario-repair）。

    调用方已完成读取及 role/spec 戳校验时可经 `data` 直传解析结果，本函数
    跳过二次 read_text（共享文件两次读取之间可能被其它 spec 覆写，绕过
    戳校验被误采信）。

    `role_label`：missing 日志的 agent 角色标注（fix-code-review）。非
    verifier 读取路径（如 `_read_planner_result` 的 planner-plan 结果兜底）
    复用本读取器时传入自身角色，避免缺失日志固定措辞「Verifier result
    file not found」误导排障方向（实际是 planner-plan run 未产出结果文件）。
    """
    if data is None:
        if not result_path.exists():
            pipeline._context.logger.warning(
                "pm_engine",
                f"{role_label} result file not found: {result_path}",
            )
            return VerdictReadResult.failure("missing", f"{result_path}")
        try:
            data = json.loads(result_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
            # UnicodeDecodeError（非 UTF-8 字节）属产物内容损坏而非 IO 失败：
            # 归 parse 分池（与 pipeline.py 读取点捕获口径对齐），不可读仍
            # fail-closed 返回 ok=False，绝不放行。
            # RecursionError（深层嵌套损坏产物）同样是内容损坏，同归 parse。
            pipeline._context.logger.warning(
                "pm_engine",
                f"Failed to read {role_label} result (fail-closed): {e}",
            )
            return VerdictReadResult.failure("parse", f"{e}")
        except OSError as e:
            # IO 失败（权限/设备错误等）≠ 产物格式损坏：独立 reason=io-error，
            # 与 json.JSONDecodeError 的 parse 分池，下游按 reason 排障不误读为
            # 格式损坏（调用方统一按不可读处置，不受新 reason 影响）。
            pipeline._context.logger.warning(
                "pm_engine",
                f"Failed to read {role_label} result (fail-closed): {e}",
            )
            return VerdictReadResult.failure("io-error", f"{e}")
    if not isinstance(data, dict):
        pipeline._context.logger.warning(
            "pm_engine",
            f"Unknown verifier result structure (fail-closed): {result_path}",
        )
        return VerdictReadResult.failure("parse", f"顶层非对象: {result_path}")
    status = data.get("status", "")
    # 类型收口先行（code-review item 7210c5bab29d）：verifier/judge 输出漂移
    # 可把 status 写成 list/dict 等合法 JSON 非字符串——不可哈希值做 frozenset
    # 成员测试抛 TypeError，沿裁决读取链上穿（legacy 路径无 try 包裹），把
    # 「白名单外一律 ok=False」的 fail-closed 契约替换成未预期异常路径。
    if not isinstance(status, str) or status not in PLANNER_RESULT_STATUS_WHITELIST:
        # fail-closed：白名单外 status（如 implementer 共享文件残留的
        # success/error）不得被当成 verified 放行（历史日志：
        # "Unknown verifier status: 'success', treating as verified"）。
        pipeline._context.logger.warning(
            "pm_engine",
            f"Unknown {role_label} status: '{status}' (fail-closed, not treating " "as verified)",
        )
        return VerdictReadResult.failure("unknown-status", f"status='{status}'")
    bugs = data.get("bugs", [])
    bug_count = len(bugs) if isinstance(bugs, list) else 0
    pipeline._context.logger.info(
        "pm_engine",
        f"{role_label} result: status={status}, bugs={bug_count}",
    )
    return VerdictReadResult.success(status, data=data)


def verify_progress_dir(pipeline, spec_name: str) -> Path:
    """per-spec verify-progress 目录单源解析（``<root>/.fenix/verify-progress/<spec>``）。

    code-review item fae612654f4f：裁决结果路径（本模块）与 fail_history
    台账路径（infra_classify._fail_history_path）原先各自手写同款拼接，
    目录名/层级调整时漏改其一会使台账与裁决产物落不同目录、回拨参考失配
    ——收敛到本助手后两处恒同源。

    spec_name 经 safe_component 净化（code-review item dd07c72fe22d，与引擎
    写侧 _save_report、fastlane._verify_dir 同款 a8a7ad6d880e）：病理形态
    spec_name 时本单源的读侧不再落到与净化后 report.json 不同的未净化目录，
    fail-closed 读取不会把「净化目录有报告」误判成「无报告」。
    """
    return (
        pipeline._context.project_root / ".fenix" / "verify-progress"
        / safe_component(spec_name)
    )


def _verify_progress_result_paths(pipeline, spec_name: str) -> tuple:
    """verifier 结果文件路径解析：per-spec primary 优先 + 主树共享 fallback。

    fix-deferred-findings 整洁类（零行为变化）：_read_planner_result /
    _read_verdict / legacy._run_legacy_verification 三处重复的
    「verify-progress/<spec>/.fenix-run-result.json → 共享文件」解析
    收敛到本助手。
    """
    primary = verify_progress_dir(pipeline, spec_name) / ".fenix-run-result.json"
    fallback = pipeline._context.project_root / ".fenix" / ".fenix-run-result.json"
    return primary, fallback


# 公开别名（跨模块消费走公开名，不 import 私有符号；同 scenario_gate.atomic_write_text
# 先例，code-review item 7e0a1ea1daf5）
verify_progress_result_paths = _verify_progress_result_paths


# 公开别名（跨模块消费走公开名，不 import 私有符号；同 is_verifier_dispatch_stamp
# 先例，code-review item 6194cae8960d）。非 is_ 谓词形态命名：返回
# (ok, reason) 二元组而非布尔，防消费方按 is_ 惯例直接 if 元组恒真
# （code-review item f6d318110140）。
verifier_stamp_gate = _verifier_stamp_gate


def _read_shared_result(
    pipeline,
    path: Path,
    spec_name: str,
    require_verifier_role: bool,
    role_label: str = "Verifier",
) -> VerdictReadResult:
    """主树共享回退文件的统一读取（fix-code-review DRY）。

    收敛 `_read_planner_result` / `_read_verdict` 对同一共享回退路径重复的
    「read_text → json.loads → spec 戳不符记 WARNING 返回 foreign-stamp →
    委托 `_read_verifier_result`」骨架；role 校验差异以 require_verifier_role
    布尔参数表达，戳规则唯一实现在 `_verifier_stamp_gate`（fix-code-review
    DRY），后续护栏规则变更（如新增戳字段）只改该助手，本函数只表达失败
    处置。

    两入口历史行为逐字保留（勿合并归一）：
    - require_verifier_role=True（_read_verdict）：data 非对象直接返回
      failure("parse", "<path>: 顶层非对象")（不记日志）；role≠verifier
      记 WARNING 返回 foreign-role；foreign-stamp WARNING 用 shared 措辞。
    - require_verifier_role=False（_read_planner_result）：无 role 校验，
      非对象交由委托的 `_read_verifier_result` 按 fail-closed 归因 parse；
      foreign-stamp WARNING 沿用 stale 措辞。

    `role_label`：透传给委托的 `_read_verifier_result` 的 agent 角色标注，
    使 missing/parse/unknown-status 日志按调用车道归因（fix-code-review）；
    缺省 Verifier 保持 `_read_verdict` 既有行为不变。
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
        # UnicodeDecodeError（非 UTF-8 字节）属产物内容损坏而非 IO 失败：归
        # parse 分池（与 pipeline.py 读取点捕获口径对齐），仍 fail-closed。
        # RecursionError（深层嵌套损坏产物）同归 parse。
        return VerdictReadResult.failure("parse", f"{path}: {e}")
    except OSError as e:
        # IO 失败（权限/设备错误等）≠ 产物格式损坏：独立 reason=io-error，与
        # _read_verifier_result 主路径的分池口径对齐（code-review item
        # 6b02308f9192）——共享回退路径上的权限/设备错误不再被误读为格式
        # 损坏；下游按不可读 fail-closed 处置不变，仅 reason 文本分池。
        return VerdictReadResult.failure("io-error", f"{path}: {e}")
    if require_verifier_role and not isinstance(data, dict):
        return VerdictReadResult.failure("parse", f"{path}: 顶层非对象")
    # ── role/spec 戳校验唯一实现在 _verifier_stamp_gate（evo-verifier-result-
    # single-source R1，fix-code-review DRY）：主树共享文件只认 role=verifier
    # 的 legacy verifier 写入；role 缺失视为旧格式遗留、role≠verifier 视为
    # 其它 agent 残留（如 implementer 的 status=success），一律不作为验证
    # 裁决。本函数只表达失败处置（WARNING 措辞 + failure 归因）。
    ok, reason = _verifier_stamp_gate(data, spec_name, require_verifier_role)
    if not ok:
        stamped = data.get("spec") if isinstance(data, dict) else None
        if reason == "foreign-role":
            role = data.get("role")
            pipeline._context.logger.warning(
                "pm_engine",
                f"Ignoring shared result file {path}: role={role!r} != "
                f"'verifier'（implementer 残留/旧格式遗留，不作为验证裁决）",
            )
            return VerdictReadResult.failure("foreign-role", f"{path}: role={role!r}")
        stamp_log_label = "shared result file" if require_verifier_role else "stale result file"
        pipeline._context.logger.warning(
            "pm_engine",
            f"Ignoring {stamp_log_label} {path}: " f"spec='{stamped}' != '{spec_name}'",
        )
        return VerdictReadResult.failure("foreign-stamp", f"{path}: spec='{stamped}'")
    # 单次读取贯穿戳校验与采信（复用首次解析的 data，消除两次读取之间
    # 文件被其它 spec 覆写、绕过 spec 戳比对按白名单采信的 TOCTOU 窗口）。
    return _read_verifier_result(pipeline, path, data=data, role_label=role_label)


def _read_planner_result(pipeline, spec_name: str) -> VerdictReadResult:
    """读取 Planner 写入的结果文件，返回结构化三态结果（fail-closed）。

    优先读 verify-progress/<spec>/.fenix-run-result.json（Planner prompt 中
    指定的确定性产物路径），回退主树 .fenix/.fenix-run-result.json（兼容旧行为：
    planner 把结果写到 worktree 根、由 _execute_agent 复制到主树的情况）。

    背景：主树 .fenix/.fenix-run-result.json 是共享文件，implementer 成功时也会
    写入（status=success/error）。planner 若把 plan-ready/verified 写到别处，
    pm_engine 误读主树共享文件会看到 implementer 残留状态（不在
    verified/bug-found/plan-ready 白名单），误判「Planner 未生成有效场景」，
    进而降级旧版 verifier 导致验证反复失败（admin 处置根因）。

    fix-verdict-read-failclosed：不可读（含 fallback spec-stamp 拦截的
    foreign 残留）一律返回 ok=False，绝不以 None 等价 verified。
    """
    primary, fallback = _verify_progress_result_paths(pipeline, spec_name)
    if primary.exists():
        # planner 车道日志按 Planner 归因（fix-code-review）：missing/parse/
        # unknown-status 勿沿用读取器默认的 Verifier 措辞误导排障方向。
        return _read_verifier_result(pipeline, primary, role_label="Planner")
    # 共享结果文件护栏：主树共享文件携带的 spec 与当前 spec 不符时视为残留忽略
    # （与 _read_implementer_result 相同语义），避免误读其它 spec 的
    # implementer 残留状态。
    if fallback.exists():
        return _read_shared_result(
            pipeline, fallback, spec_name, require_verifier_role=False, role_label="Planner"
        )
    # 兜底缺失（primary/fallback 均无）：missing 日志按 planner 语境标注
    # （fix-code-review），勿沿用读取器默认的 Verifier 措辞误导排障方向。
    # 下行兜底调用的 missing 日志只含 fallback 路径，会误导人工优先检查主
    # 树共享文件而非 planner prompt 指定的 per-spec primary（code-review
    # item 3621aa0eb051），故先显式记一条含双路径候选落点的 WARNING。
    pipeline._context.logger.warning(
        "pm_engine",
        f"Planner result file not found (both candidate paths): "
        f"primary={primary}, fallback={fallback}",
    )
    return _read_verifier_result(pipeline, fallback, role_label="Planner")


def _read_verdict(pipeline, spec_name: str) -> VerdictReadResult:
    """统一裁决读取入口（evo-verifier-result-single-source R1）。

    裁决读取仅以 verify-progress/<spec>/.fenix-run-result.json 为单一来源；
    主树共享 .fenix/.fenix-run-result.json 仅作兼容回退，且回退必须先过
    role/spec 戳校验（再交由调用方的陈旧护栏/状态机判据处置）。

    fix-verify-verdict-run-attribution D2 三分支判据（消费侧归属校验）：
    1. **采信**：status 白名单内的正常裁决——含既有无 role 戳的新鲜 primary
       直写形态（agent/judge 正常产物），照既有 primary 豁免口径采信，
       MUST NOT 把 role 门套到 primary（judge_gate 快道 D3 教训：role 门
       套到 primary 会把本轮 verifier 现写裁决拒掉）；
    2. **本轮未产出裁决**：文件仍为本次派发预写戳原样（role=verifier 且
       status=dispatched 且 spec 戳匹配，判据单点
       ``_is_verifier_dispatch_stamp``）→ 返回 failure("not-produced")，
       调用方走既有 fail-closed（blocked + critical 告警），不引用残留
       内容作裁决；
    3. **残留**：陈旧 mtime / 异 spec 戳 / 异归属形态 → 照既有 reason 归因
       （foreign-role/foreign-stamp/unknown-status + 调用方 mtime 陈旧
       护栏），由调用方先归档 ``.stale-<ts>`` 再 fail-closed（不再走
       stale/foreign「replayed」重派语义——处置在 legacy.py 消费分支）。

    - 优先 verify-progress/<spec>/.fenix-run-result.json（per-spec 隔离的
      确定性产物路径，judge/verifier 新式写入落点，直接采信）；
    - 缺失时回退主树共享文件——但仅当 role=verifier（legacy verifier 的
      唯一采信角色）且 spec 戳匹配才继续读取；role≠verifier 或缺 role 的
      共享文件一律不采信（implementer 残留 status=success / 旧格式遗留），
      返回 failure("foreign-role")。该 role 校验**不依赖 run_id 可解析**，
      修复 _verifier_result_is_stale 的 run_id fail-open：旧实现在 run_id
      不匹配 ``-\\d{10,}-a\\d+$`` 时直接返回 False 不判陈旧，导致
      implementer 残留 status=success 仍落入 blocked 分支（add-web-ui
      误判链，两次复发）；
    - 仍无结果文件则返回 failure("missing")（unreadable 语义）。

    不可读（missing/parse/io-error/unknown-status/foreign-role/foreign-stamp/
    not-produced）一律返回 ok=False 的 VerdictReadResult，**绝不**以 None
    等价放行（fail-closed）。
    """
    primary, shared = _verify_progress_result_paths(pipeline, spec_name)
    if primary.exists():
        # ── D2 分支②先判：派发预写戳原样 → 「本轮未产出裁决」────────
        # 单次读取贯穿戳判定与采信（data 直传 _read_verifier_result，消除
        # 两次读取之间文件被覆写的 TOCTOU 窗口，与 _read_shared_result 同
        # 款口径）。解析失败时 data=None 交由 _read_verifier_result 重读并
        # 按既有 missing/parse/io-error 口径归因（fail-closed 不变）。
        stamp_probe = None
        try:
            stamp_probe = json.loads(primary.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError):
            # RecursionError（深层嵌套损坏产物）同属不可读，回落 data=None
            # 重读并交由 _read_verifier_result 按 parse 口径 fail-closed 归因。
            stamp_probe = None
        if _is_verifier_dispatch_stamp(stamp_probe, spec_name):
            pipeline._context.logger.warning(
                "pm_engine",
                f"Verifier result file still at dispatch prewrite stamp "
                f"（本轮未产出裁决）: {primary}",
            )
            return VerdictReadResult.failure(
                "not-produced",
                f"{primary}: 派发预写戳原样（role=verifier, status=dispatched）",
            )
        # 合法 JSON 非 dict 形态（数组/字符串/数字等）同样直传，交由
        # _read_verifier_result 既有 isinstance(data, dict) 分支按 parse 口径
        # 归因，单次读取承诺覆盖全部合法 JSON 形态（code-review item
        # 9b5a5a63d6b9）；仅首次读取抛 OSError/解码失败（stamp_probe=None）
        # 保留 data=None 重读回退。
        return _read_verifier_result(pipeline, primary, data=stamp_probe)

    if not shared.exists():
        return VerdictReadResult.failure("missing", f"{shared}")
    return _read_shared_result(pipeline, shared, spec_name, require_verifier_role=True)
