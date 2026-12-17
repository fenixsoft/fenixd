"""core/pm_engine/promotion.py — 共享晋升函数（add-draft-promotion-gate D2）。

自动晋升链与人工放行通道（Dashboard API、CLI）共用此模块，确保晋升语义一致：
软化 → lint → 判定（返回 ok/violations，由调用方执行 transition + 派发）。
"""

from pathlib import Path
from typing import Optional

# tasks 段 lint 消息前缀（code-review item 96cf07eec4a5）：本模块的 tasks 段
# lint 拼接（promote_drafted 第 4 步）是全库唯一生成点；EventBus 的 tasks.md
# 即时唤醒识别（_TASKS_LINT_WAKE_PHRASE）与测试断言（test_promotion_tasks_
# wakeup / test_daemon_errors_selfheal_exemption）均导入本常量消费。此前四处
# 独立字面量仅靠注释互指，生成点措辞漂移即令唤醒匹配恒失配——lint 失败的
# drafted spec 静默失去秒级重评、退化为最长一个 poll_interval 的全扫兜底。
# 改措辞 = 改本常量，消费面自动跟随。
TASKS_LINT_MSG_PREFIX = "tasks.md 可解析性 lint 未通过"

# docs-impact 声明 lint 消息前缀（docs-impact-declaration D2 措辞纪律）：本
# 模块的 docs-impact lint 拼接段（promote_drafted 第 4 步）是该前缀的**全库
# 唯一生成点**；EventBus 的晋升失败即时唤醒识别与测试断言按字面量消费 lint
# 失败文本（与上方 TASKS_LINT_MSG_PREFIX 注释警示的同类敏感面）——本前缀为
# 独立字面量，不与 Deliverables/tasks 前缀共用拼接，生成点措辞漂移即令唤醒
# 匹配失配、lint 失败的 drafted spec 静默失去秒级重评。改措辞 = 改本常量，
# 消费面自动跟随。
DOCS_IMPACT_LINT_MSG_PREFIX = "docs-impact 声明 lint 未通过"

# dispute 审计快照读取失败的占位注记（code-review item 4d3e57ef58d4）：
# before/after 快照 read_text 抛 OSError/UnicodeDecodeError 时不得以空串
# 落审计 diff——空串会把「读取失败」呈现为「tasks.md 被清空」（after 侧）
# 或「凭空写入」（before 侧），dispute 仲裁与人工审计对软化动作的定性与
# 追责失真。落自描述占位注记（非空串、非文件内容形态）在 diff 内嵌显式
# 区分，异常细节以同刻 pm_engine 非阻塞 warning 留痕（口径同下方审计
# 写盘失败 warning）。diff 字段无程序化消费方（凭据/豁免判定只读
# type/verdicts，见 deliverables._relocation_target_in_records /
# _has_soften_audit），由人工复核消费，占位注记不破坏其结构。
_SNAPSHOT_READ_FAILED_NOTE = (
    "<audit-note: tasks.md {side} 快照读取失败（{err}）——"
    "占位注记非文件内容，异常细节见 pm_engine warning>"
)


def _read_audit_snapshot(tasks_path, logger, spec_name, side):
    """读取 tasks.md 快照供审计 diff；读取失败落占位注记 + 非阻塞 warning。

    返回 (文本, 是否读取成功)。文件不存在由调用方先行 exists() 判定——
    不存在属合法「无内容」而非读取失败，保持空串语义不变（仅 before 侧；
    after 侧 softened 非空时文件必然刚被写侧落盘，无前置判定直接调用，
    FileNotFoundError 等 OSError 亦落占位注记，见 item 057757b43bc9）。
    """
    try:
        return tasks_path.read_text(encoding="utf-8"), True
    except (OSError, UnicodeDecodeError) as e:
        logger.warning(
            "pm_engine",
            f"晋升软化审计 {side} 快照读取失败 '{spec_name}'（非阻塞）: "
            f"{type(e).__name__}: {e}",
        )
        return (
            _SNAPSHOT_READ_FAILED_NOTE.format(side=side, err=type(e).__name__),
            False,
        )


def promote_drafted(
    project_root: Path,
    spec_name: str,
    *,
    state_machine,
    logger,
    config: Optional[dict] = None,
) -> dict:
    """共享晋升函数：软化 + lint + 判定。

    Args:
        project_root: 项目根路径
        spec_name: SPEC 名称
        state_machine: StateMachine 实例（用于读取状态与写入 error）
        logger: 日志实例（需有 info/warning/error 方法）

    Returns:
        {"ok": True, "violations": [], "next_status": "ready"|"reviewing"} — 可晋升
        （调用方须按 next_status 决定 transition 目标再派发；取值由评审门禁判定：
        should_skip_review 判定跳过评审（gates.spec_review_mode / fast-track）→ "ready"，
        否则 → "reviewing"；config 为 None 时不做评审判定，恒 "ready"）
        {"ok": False, "violations": [...], "error_written": True} — lint 违规
        （含 SPEC 目录缺失，见第 1.5 步入口拦截），
        STATE error 已写入
        {"ok": False, "violations": [...], "error_written": False} — lint 违规，
        但写前复查放弃 error 直写：写盘前重读发现 spec 已冻结（冻结现场保留
        待人工解冻），或 status 已非 drafted（窗口内被人工 CLI/Dashboard 并发
        晋升，陈旧 lint 结论不覆写外部推进后的状态）。violations 照常返回由
        调用方呈现，STATE error 保留原值。消费方 MUST NOT 依赖 ok=False +
        violations 形态推断 STATE error 已写入，须以 error_written 区分子情况
        （update_spec 写盘失败时亦以 (ok=False, error_written=False) 表达）
        {"ok": False, "reason": "..."} — 拒绝（不存在 / 非 drafted / 其它原因）
    """
    # 0. spec 名路径安全筛查（code-review item 6a60b6811352，对齐 family.py
    #    _do_spec_bug_found 3965b45995f1 / arbiter 回扫的同款守卫范式）：下游
    #    软化写点（第 2 步 soften_unsatisfiable_declarations 机械改写
    #    spec/changes/<名>/tasks.md 声明行，含 before/after 快照与审计写）与
    #    各 lint 读点（第 3 步）均把 spec_name 直接内插路径，上游
    #    state_machine.add_spec 无字符集约束，含路径分隔符或 '..' 分量的名字
    #    会把软化写点引到规格目录之外。拼点前按分量拒绝（serving.
    #    _spec_name_path_error 同口径，不做 slug 改写、不改写其文案），三条
    #    调用通道（engine 自动晋升 / CLI promote / Dashboard promote_spec）
    #    无差别消费；拒绝形态与本函数既有 {"ok": False, "reason": ...} 失败
    #    返回口径一致（docstring「其它原因」已涵盖）。
    from core.pm_engine.verification.serving import _spec_name_path_error

    unsafe_reason = _spec_name_path_error(spec_name)
    if unsafe_reason:
        logger.warning(
            "pm_engine",
            f"Promotion rejected '{spec_name}': {unsafe_reason}",
        )
        return {"ok": False, "reason": unsafe_reason}

    # 1. 检查 SPEC 是否存在且处于 drafted 状态
    # STATE 读取异常收口（code-review item a3a66f93f233，对齐 task_reflow.
    # reflow_spec 首读口径）：read_one 走 STATE.md 全量解析，OSError（磁盘
    # IO 故障/权限）与 UnicodeDecodeError（编码损坏，ValueError 子类）均
    # 直接抛出；engine.handle_event 无 except 兜底，异常会沿事件链上抛中断
    # 当前件处理。收口为既有 {"ok": False, "reason": ...} 结构化失败。
    try:
        entry = state_machine.read_one(spec_name)
    except (OSError, ValueError) as e:
        logger.warning(
            "pm_engine",
            f"Promotion rejected '{spec_name}': "
            f"入口状态读取失败（STATE.md IO 异常: {e}）",
        )
        return {
            "ok": False,
            "reason": f"spec '{spec_name}' 状态读取失败（STATE.md IO 异常: {e}）",
        }
    if entry is None:
        return {"ok": False, "reason": f"spec '{spec_name}' not found in STATE.md"}
    # STATE 坏条目防御（code-review item 0cb888949edb，对齐本文件软化前复查
    # 8bddd0b8889d / error 写前复查同款非 dict 守卫范式）：read_one 返回非 dict
    # 真值脏条目（STATE 被人工编辑/部分损坏写入）时下方 .get 抛 AttributeError，
    # 异常沿 promote_drafted 直接上抛，中断 engine 周期扫描 / CLI / Dashboard
    # 三条晋升通道的当前件处理——入口读恰是同一危害面的最上游读取点。非 dict
    # 即状态不可判，WARNING 留痕并按既有 {"ok": False, "reason": ...} 拒绝口径
    # 返回，待条目修复后周期重评。
    if not isinstance(entry, dict):
        logger.warning(
            "pm_engine",
            f"Promotion rejected '{spec_name}': "
            "入口读取发现 STATE 条目非 dict（脏值），无法判状态——"
            "拒绝晋升，待条目修复后周期重评",
        )
        return {"ok": False, "reason": "STATE 条目脏值无法判状态"}
    status = entry.get("status", "")
    if status != "drafted":
        return {"ok": False, "reason": f"spec '{spec_name}' status is '{status}', not 'drafted'"}

    # 1.5 SPEC 目录存在性校验（code-review item aea24eef0e8e）：STATE drafted
    #     条目对应的 SPEC 目录缺失（已删除 / 归档竞态遗留）时，_lint 执行器
    #     对缺失目录 fail-open 返回空列表，两项晋升门禁空转放行；
    #     should_skip_review 对目录缺失保守返回 False 仅使其落 reviewing，
    #     STATE error 无违规可写，人工与看板拿不到「目录已缺失」诊断。
    #     此处在入口显式判定，缺失时于第 3 步合成一条 lint 违规，交由第 4 步
    #     既有违规处理（冻结/状态写前复查 + STATE error 直写 + violations
    #     返回）统一收口，三条调用通道（engine 自动晋升 / CLI promote /
    #     Dashboard promote_spec）无差别消费，不再空转放行。
    spec_dir_missing = not (project_root / "spec" / "changes" / spec_name).is_dir()

    # 2. 晋升前软化（soften_unsatisfiable_declarations + DisputeAuditStore 审计）
    #    软化编排异常降级 warning（fail-safe，不阻塞晋升流程）
    try:
        from core.deliverables import soften_unsatisfiable_declarations

        spec_dir = project_root / "spec" / "changes" / spec_name
        # tasks_path 绑定在分支外（spec_dir 拼接无需目录存在）：软化分支的
        # after 快照同样引用它，若仅在 is_dir() 块内绑定，目录缺失时会抛
        # UnboundLocalError 并被外层 except 吞成「软化编排异常」，归因失真
        tasks_path = spec_dir / "tasks.md"
        # 快照声明段（before）：供审计 diff。读取失败落占位注记而非空串
        # （code-review item 4d3e57ef58d4，见 _read_audit_snapshot）——空串
        # 会让审计 diff 呈现为「声明段原本为空/凭空写入」，定性失真
        before_text = ""
        if spec_dir.is_dir():
            if tasks_path.exists():
                before_text, _ = _read_audit_snapshot(
                    tasks_path, logger, spec_name, "before"
                )
        # 写前冻结复查（code-review item 147e4ddabcfc，对齐第 4 步
        # 29de1ddc2fbc 的 error 写前冻结复查口径）：入口 status 快照（本函数
        # 第 1 步）到软化写盘隔着声明段快照读取等文件 I/O，窗口内 spec 可能
        # 已被并发冻结——软化经 soften_declared_kind 机械改写 tasks.md 声明
        # 行且不走 update_spec（冻结剥离分支拦不住），自动化在冻结窗口内改动
        # 冻结 SPEC 的 tasks.md 违背「冻结现场保留待人工解冻」纪律。发现冻结
        # 即跳过软化（softened 置空，审计 diff 亦随之跳过），lint 照常执行，
        # 违规交由第 4 步写前复查 + error 直写统一收口。
        from core.state_machine import FROZEN_FIELD

        # 软化前复查读取异常收口（code-review item a3a66f93f233，对齐
        # task_reflow.reflow_spec 口径）：不包进外层「软化编排异常」降级，
        # 否则 IO/编码故障被吞成软化跳过且归因失真；返回结构化失败。
        try:
            soften_recheck = state_machine.read_one(spec_name) or {}
        except (OSError, ValueError) as e:
            logger.warning(
                "pm_engine",
                f"Promotion rejected '{spec_name}': "
                f"软化前复查状态读取失败（STATE.md IO 异常: {e}）",
            )
            return {
                "ok": False,
                "reason": (
                    f"spec '{spec_name}' 软化前复查状态读取失败"
                    f"（STATE.md IO 异常: {e}）"
                ),
            }
        # STATE 坏条目防御（code-review item 8bddd0b8889d，对齐 family.py
        # 48e4948b4a9c / 805ef2576e49 范式）：read_one 返回非 dict 真值脏条目
        # （or {} 只兜 None）时 .get 抛 AttributeError——其在软化 try 块内会被
        # 吞成「软化编排异常」，软化被跳过且归因失真。非 dict 即冻结态未知，
        # 按「读不到→不软化」同向跳过软化改写（机械改写 tasks.md 的风险方向
        # 与已冻结一致），WARNING 留痕待条目修复后周期重评。
        if not isinstance(soften_recheck, dict):
            logger.warning(
                "pm_engine",
                f"Promotion soften skipped '{spec_name}': "
                "软化前复查发现 STATE 条目非 dict（脏值），冻结态未知——"
                "跳过软化改写，待条目修复后周期重评",
            )
            softened = []
        elif soften_recheck.get(FROZEN_FIELD):
            logger.warning(
                "pm_engine",
                f"Promotion soften skipped '{spec_name}': "
                "软化前复查发现已冻结——跳过软化改写，冻结现场保留待人工解冻",
            )
            softened = []
        else:
            softened = soften_unsatisfiable_declarations(spec_dir, project_root)
        if softened:
            logger.info(
                "pm_engine",
                f"晋升前软化声明 '{spec_name}': "
                f"{[s['element'] for s in softened]}（kind → reference）",
            )
            # 快照软化后声明段（after）。读取失败落占位注记而非空串
            # （code-review item 4d3e57ef58d4，见 _read_audit_snapshot）——
            # 空串会让审计 diff 呈现为「软化把声明段清空」，定性失真。
            # 不前置 exists() 判定（code-review item 057757b43bc9）：softened
            # 非空意味着 tasks.md 刚被软化机械改写落盘，此处不存在只能是写后
            # 到读前被并发删除（归档竞态），属异常形态而非「合法无内容」——
            # 前置 exists() 落空串会复刻占位注记机制要防的定性失真，统一走
            # _read_audit_snapshot 占位注记（before 侧保留 exists()：软化前
            # 文件可合法不存在，空串语义成立，两侧区分口径由此一致）
            after_text, _ = _read_audit_snapshot(
                tasks_path, logger, spec_name, "after"
            )
            try:
                from core.admin_store import DisputeAuditStore

                DisputeAuditStore(project_root, logger).append(
                    {
                        "spec": spec_name,
                        "trigger_run_id": "",
                        "judge_run_id": "",
                        "verdicts": [
                            {
                                "element": s["element"],
                                "verdict": "reference",
                                "reasoning": (f"promotion-soften: {s['reason']}"),
                            }
                            for s in softened
                        ],
                        "diff": {
                            "before": before_text,
                            "after": after_text,
                        },
                    }
                )
            except Exception as e:
                logger.warning(
                    "pm_engine",
                    f"晋升软化审计写盘失败 '{spec_name}'（非阻塞）: {e}",
                )
    except Exception as e:
        logger.warning(
            "pm_engine",
            f"晋升前软化编排异常 '{spec_name}'（降级走既有 lint 判定）: {e}",
        )

    # 3. 晋升 lint（deliverables 声明形态校验 + tasks.md 可解析性校验
    #    + title 存在性校验，add-spec-title-promotion-gate D1 + docs-impact
    #    声明块校验，docs-impact-declaration D2 + locale 取值校验，
    #    add-spec-level-locale-override 2.1）
    violations = _lint_deliverable_declarations(project_root, spec_name, logger)
    tasks_violations = _lint_tasks_parseable(project_root, spec_name, logger)
    title_violations = _lint_title(project_root, spec_name, logger)
    docs_impact_violations = _lint_docs_impact(project_root, spec_name, logger)
    # integration_verify 声明值布尔校验（add-integration-verify：声明值仅接受
    # 布尔，非法值阻止提升——fail-closed，未声明/合法布尔零输出）
    iv_violations = _lint_integration_verify(project_root, spec_name, logger)
    # SPEC locale 取值校验（add-spec-level-locale-override 2.1 / D4）：locale
    # 出现且取值不在 zh/en 时违规；缺失不违规（零迁移，读侧回退项目 locale）
    locale_violations = _lint_locale(project_root, spec_name, logger)
    # 1.5 步判定目录缺失：各项 lint 对缺失目录必返回空（fail-open），此处
    # 显式合成违规条目交由第 4 步统一处理（写前复查 + error 直写 + violations 返回）
    dir_missing_violation = None
    if spec_dir_missing:
        # 文案刻意不写门禁具体数量（上方五次 lint 调用还会随门禁扩充增删），
        # 避免 STATE error 固定句式与门禁清单数量漂移（code-review 0a4bacc2d4c1）
        dir_missing_violation = (
            f"SPEC 目录缺失：spec/changes/{spec_name}/ 不存在"
            "（STATE 残留或归档竞态遗留），晋升 lint 门禁无法执行"
        )
        violations = [dir_missing_violation] + list(violations)

    # 4. 违规判定：有违规 → 写 STATE error + 返回失败
    # 合并式只在此合成一次（含目录缺失合成条目，已在上一步拼入 violations
    # 头部），下方全部早退 return 统一引用 all_violations——新增 lint 项时
    # 只改这一行，各失败分支返回的违规清单不会随分支漂移。
    all_violations = (
        violations + tasks_violations + title_violations + docs_impact_violations
        + iv_violations + locale_violations
    )
    if (
        violations or tasks_violations or title_violations or docs_impact_violations
        or iv_violations or locale_violations
    ):
        msgs = []
        # 目录缺失合成条目（1.5 步拼入 violations 头部）自带完整句式，归因
        # 在「SPEC 目录已缺失」而非 Deliverables 声明形态——单列成段组装，
        # 不并入 Deliverables lint 前缀段（code-review item 758a4bd17467，
        # 避免人工按声明整改方向排查无果）。violations 本体不动（仍含合成
        # 条目），下方 all_violations 各失败分支返回清单不漂移的口径不变。
        deliverable_violations = [
            v for v in violations if v != dir_missing_violation
        ]
        if dir_missing_violation:
            msgs.append(dir_missing_violation)
        if deliverable_violations:
            msgs.append(
                "Deliverables 声明 lint 未通过：" + "；".join(deliverable_violations)
            )
        if tasks_violations:
            msgs.append(TASKS_LINT_MSG_PREFIX + "：" + "；".join(tasks_violations))
        if title_violations:
            msgs.append(
                "SPEC 标题存在性 lint 未通过：" + "；".join(title_violations)
            )
        # docs-impact 声明 lint 段（docs-impact-declaration D2）：独立前缀
        # 常量拼接，不与 Deliverables/tasks 前缀共用（字面量敏感面见模块顶
        # 部 DOCS_IMPACT_LINT_MSG_PREFIX 注释——全库唯一生成点）
        if docs_impact_violations:
            msgs.append(
                DOCS_IMPACT_LINT_MSG_PREFIX + "：" + "；".join(docs_impact_violations)
            )
        # integration_verify 声明值 lint 段（add-integration-verify）：独立前缀
        if iv_violations:
            msgs.append(
                "integration_verify 声明 lint 未通过：" + "；".join(iv_violations)
            )
        # SPEC locale 取值 lint 段（add-spec-level-locale-override 2.1）：独立前缀
        if locale_violations:
            msgs.append(
                "SPEC locale 取值 lint 未通过：" + "；".join(locale_violations)
            )
        err = "；".join(msgs)
        logger.error(
            "pm_engine",
            f"Promotion lint failed '{spec_name}': {err}",
        )
        # 写前冻结复查（code-review item 29de1ddc2fbc，对齐 dispatch/rollback
        # ._rollback_frozen_recheck 先例）：入口 status 快照（本函数第 1 步）到
        # 此处隔着软化编排与两项 lint 的文件 I/O，窗口内 spec 可能已被并发
        # 冻结——frozen 条目的 update_spec 只剥 status 键，本 error 直写照常
        # 生效，会覆盖内嵌「原状态 X」的冻结 error，人工解冻经 parse_orig_status
        # 无法还原。发现冻结即放弃本次 error 写（violations 照常返回，由调用方
        # 呈现），冻结现场保留待人工解冻后重新晋升。
        from core.state_machine import FROZEN_FIELD

        # 写前复查读取异常收口（code-review item a3a66f93f233，对齐
        # task_reflow.reflow_spec 口径）：此处 try 块之外，IO/编码故障原样
        # 上抛会中断三条晋升通道的当前件处理；状态不可判即放弃本次 error
        # 直写并返回 {"ok": False, "reason": ...} 结构化失败。
        try:
            recheck = state_machine.read_one(spec_name) or {}
        except (OSError, ValueError) as e:
            logger.warning(
                "pm_engine",
                f"Promotion lint error write abandoned '{spec_name}': "
                f"写前复查状态读取失败（STATE.md IO 异常: {e}）——"
                "放弃 error 直写，待 IO 恢复后周期重评",
            )
            return {"ok": False, "reason": (
                f"spec '{spec_name}' 写前复查状态读取失败"
                f"（STATE.md IO 异常: {e}）"
            )}
        # STATE 坏条目防御（code-review item 8bddd0b8889d，对齐 family.py
        # 48e4948b4a9c / 805ef2576e49 范式）：read_one 返回非 dict 真值脏条目
        # （or {} 只兜 None）时 .get 抛 AttributeError——此处 try 块之外，异常
        # 会沿 promote_drafted 直接上抛，中断 engine 周期扫描 / CLI / Dashboard
        # 三条晋升通道的当前件处理（与本文件 _lint 执行器及 should_skip_review
        # 「不让异常沿 promote_drafted 传播」口径一致）。非 dict 即状态不可判，
        # 与冻结/条目缺失同向放弃本次 error 直写（violations 照常返回），WARNING
        # 留痕待条目修复后周期重评。
        if not isinstance(recheck, dict):
            logger.warning(
                "pm_engine",
                f"Promotion lint error write abandoned '{spec_name}': "
                "写盘前复查发现 STATE 条目非 dict（脏值），无法判状态——"
                "放弃 error 直写，待条目修复后周期重评",
            )
            return {"ok": False, "violations": all_violations,
                    "error_written": False}
        if recheck.get(FROZEN_FIELD):
            logger.warning(
                "pm_engine",
                f"Promotion lint error write abandoned '{spec_name}': "
                "写盘前复查发现已冻结——放弃 error 直写，冻结现场保留待人工解冻",
            )
            return {"ok": False, "violations": all_violations,
                    "error_written": False}
        # 写前状态复核（code-review item 8aa4caccad7c，对齐 engine.py
        # _on_spec_verified 49044ee6e490「status 非预期即放弃写」先例）：
        # 复用上方同一 read_one 重读结果——入口 status 快照（本函数第 1 步）
        # 到此处隔着软化编排与两项 lint 的文件 I/O，窗口内 spec 可能已被
        # 人工 CLI/Dashboard 并发晋升到 ready/reviewing，陈旧 lint error
        # 落到非 drafted 条目会被 get_health_summary 计入阻塞桶、
        # check_blockers 计入挂起失败警告，误导看板与巡检。status 非
        # drafted 即与冻结同样放弃本次 error 写（violations 照常返回，由
        # 调用方呈现），让位于外部进度。
        # 条目缺失（read_one 返回 None，本分支上方 recheck 归一为空
        # dict——删除/归档竞态遗留）与「被并发晋升到非 drafted」共用本
        # 复核分支，但前者并无外部推进，须以独立文案记 warning，避免操作
        # 员按「外部进度」排障被带偏。
        if not recheck:
            logger.warning(
                "pm_engine",
                f"Promotion lint error write abandoned '{spec_name}': "
                "写盘前复核发现条目已不存在（被删除或归档）——放弃 error 直写",
            )
            return {"ok": False, "violations": all_violations,
                    "error_written": False}
        if recheck.get("status", "") != "drafted":
            logger.info(
                "pm_engine",
                f"Promotion lint error write abandoned '{spec_name}': "
                f"写盘前复核发现 status 已为 '{recheck.get('status', '')}'，"
                "非 drafted——放弃 error 直写，让位于外部进度",
            )
            return {"ok": False, "violations": all_violations,
                    "error_written": False}
        if not state_machine.update_spec(spec_name, {"error": err}):
            logger.warning(
                "pm_engine",
                f"Promotion lint error write failed '{spec_name}': "
                "update_spec 返回 False（条目缺失/原子写失败），error 未落盘",
            )
            return {"ok": False, "violations": all_violations,
                    "error_written": False}
        return {"ok": False, "violations": all_violations,
                "error_written": True}

    # 5. 全部通过，返回可晋升，并确定 next_status
    next_status = "ready"
    if config is not None:
        # 跳过评审判定
        skip = should_skip_review(project_root, spec_name, config, logger)
        if not skip:
            next_status = "reviewing"
    return {"ok": True, "violations": [], "next_status": next_status}


def _lint(project_root: Path, spec_name: str, logger, fn_name: str, label: str) -> list:
    """晋升 lint 公共执行器（fail-open）。

    fn_name 为 core.deliverables 上的 lint 函数名（函数内延迟导入防循环导入）；
    import 与执行任一环节异常（循环导入/半部署损坏/读取失败）一律降级为
    warning + 空列表（非阻塞放行），不让异常沿 promote_drafted 传播中断晋升链。
    """
    spec_dir = project_root / "spec" / "changes" / spec_name
    if not spec_dir.is_dir():
        return []
    try:
        from core import deliverables

        return getattr(deliverables, fn_name)(spec_dir, project_root)
    except Exception as e:
        logger.warning(
            "pm_engine",
            f"{label} lint 异常 '{spec_name}'（非阻塞放行）: {e}",
        )
        return []


def _lint_deliverable_declarations(project_root: Path, spec_name: str, logger) -> list:
    """Deliverables 声明形态 lint（晋升前拦截，fail-open）。"""
    return _lint(project_root, spec_name, logger, "lint_declared", "Deliverables")


def _lint_tasks_parseable(project_root: Path, spec_name: str, logger) -> list:
    """tasks.md 可解析性 lint（晋升前拦截，fail-open，task-track D2）。"""
    return _lint(
        project_root, spec_name, logger, "lint_tasks_parseable", "tasks.md 可解析性"
    )


def _lint_docs_impact(project_root: Path, spec_name: str, logger) -> list:
    """Docs Impact 声明块 lint（晋升前拦截，fail-open，docs-impact-declaration D2）。

    对齐 _lint_deliverable_declarations 形态：fn 名 ``lint_docs_impact``
    延迟解析自 core.deliverables 模块，由 _lint 公共执行器调用
    ``getattr(deliverables, fn_name)(spec_dir, project_root)``。
    """
    return _lint(project_root, spec_name, logger, "lint_docs_impact", "docs-impact")


# title 违规处方（add-spec-title-promotion-gate D5「违规消息即处方」，对齐
# 门禁平铺事故教训——不留零解释 pending）：内嵌最小写入示例与规范出处，
# 立项方（实现分支或交互会话）可零上下文补写，30 分钟周期扫描重试晋升即过。
# add-locale-driven-artifacts-and-titles 5.3：文案语言中立（title = 项目
# locale 语言的展示标题），并指引同时补齐 title_en（英文标题，缺失只告警
# 不拦截）。
_TITLE_PRESCRIPTION = (
    "处方：以 'title: <项目 locale 语言标题>' 为一行追加至该 SPEC 的 "
    ".spec.yaml 末行，并同时补齐 'title_en: <英文标题>' 行，"
    "保存后由 30 分钟周期扫描自动重试晋升即通过"
    "（双语标题生成纪律：add-locale-driven-artifacts-and-titles）"
)


class _NullLogger:
    """无 logger 上下文时的静默兜底（公开包装缺省形态用）。

    公开目录形态包装（lint_integration_verify_dir 等）允许 ``logger=None``
    （独立 CLI / 测试形态无 daemon logger 可传）；异常分支仍需调用
    ``.warning`` 留痕接口，此兜底吞掉调用不落盘——违规条目照常返回，告警
    缺席只影响日志面、不影响判定面。
    """

    def warning(self, *args, **kwargs):
        pass


_NULL_LOGGER = _NullLogger()


def _lint_title_dir(spec_dir: Path, spec_name: str, logger=None) -> list:
    """SPEC 标题存在性 lint 判定核心（目录形态单源，add-spec-title-promotion-gate D2/D4）。

    活跃 `.spec.yaml` yaml.safe_load 后 `title` 为非空 str 即通过（判定谓词
    与读侧单点 core/dashboard/data/spec_docs.read_spec_title 同源——晋升时
    change 目录必在活跃侧，无需归档回退）；文件缺失 / YAML 解析失败 /
    顶层非映射（标量/列表损坏形态，末行追加处方不适用，须重建）/
    值空白 / 非 str → 违规。机械网取 fail-closed 而非 `_lint` 族的
    fail-open：本门职责正是兜住「读侧证明不了 title 存在」的一切形态
    （提示词级纪律的会话快照盲区），异常放行等于门空转；补写一行即自愈，
    误拦代价低。`fix-cr-` 前缀豁免先判（精确字符串前缀，非正则——code-fix
    程序化模板生成通道，add-spec-chinese-title proposal 非目标；不豁免
    `fix-*` 泛前缀）。不做长度/形态校验（D3：5-25 字仍是生成纪律，读侧
    容错契约不变）。SPEC 目录缺失返回空列表——目录缺失已由 promote_drafted
    入口 1.5 步拦截，不重复产出违规条目。

    add-locale-driven-artifacts-and-titles 5.3：`title_en` 缺失只记一条
    warning（logger 缺省走 _NULL_LOGGER 静默），不计入 violations、不阻塞
    晋升——存量单字段 SPEC 由 add-english-titles-for-active-specs 回填，
    容错优先。

    add-spec-metadata-defaults-and-lint 2.1 / design D2：同一 title 通过分支
    并列产出 `locale` 缺失告警（文案与 title_en 缺失告警并列，便于 grep），
    同款只留痕不拦截；取值非法违规由独立函数 _lint_locale 承担（晋升主流程
    并列调用），此处只提示字段整行缺失，不重复产出取值信号；title 缺失走
    违规 return 的分支不告警 locale（违规本身已拦截晋升）。
    """
    if not spec_dir.is_dir():
        return []
    # D4 豁免口径先于一切读取判定
    if spec_name.startswith("fix-cr-"):
        return []
    lg = logger if logger is not None else _NULL_LOGGER
    detail = ""
    yaml_path = spec_dir / ".spec.yaml"
    if not yaml_path.is_file():
        detail = ".spec.yaml 文件不存在"
    else:
        data = None
        try:
            import yaml

            data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        except Exception:
            data = None
            detail = ".spec.yaml YAML 解析失败"
        if not detail and isinstance(data, dict):
            raw = data.get("title")
            if isinstance(raw, str) and raw.strip():
                en_raw = data.get("title_en")
                if not (isinstance(en_raw, str) and en_raw.strip()):
                    # title_en 缺失告警（5.3）：只留痕不拦截——不计入
                    # violations、晋升照常通过
                    lg.warning(
                        "pm_engine",
                        f"Title lint warning '{spec_name}': title_en 缺失"
                        "（英文标题，可选；建议同时补齐两种标题）",
                    )
                if "locale" not in data:
                    # locale 缺失告警（add-spec-metadata-defaults-and-lint 2.1 /
                    # design D2）：与 title_en 缺失告警并列产出，同款只留痕
                    # 不拦截——不计 violations、晋升照常通过。取值非法违规由
                    # _lint_locale 独立承担，此处只提示字段整行缺失；键出现
                    # 但取值为空/非法的形态不在此告警（该信号归取值门）。
                    lg.warning(
                        "pm_engine",
                        f"Spec lint warning '{spec_name}': locale 缺失"
                        "（SPEC 产物语言字段，可选；缺失按项目 general.locale"
                        " 解析，建议补写 locale: zh 或 locale: en 行）",
                    )
                return []
        if not detail and data is not None and not isinstance(data, dict):
            # 顶层非映射（整文件为标量/列表的损坏形态，code-review item
            # 7238f649c7d3）：_TITLE_PRESCRIPTION 的「末行追加 title: 行」
            # 对非映射顶层不成立（追加后 safe_load 仍非映射或解析失败），
            # 故不走末行统一处方拼接，单列文案指引重建结构自愈。
            return [
                ".spec.yaml 顶层非映射结构（整文件为标量/列表的损坏形态）；"
                "处方不适用，请重建 .spec.yaml 为键值映射"
                "（含 title: <标题> 与 title_en: <英文标题> 行），"
                "保存后由 30 分钟周期扫描自动重试晋升"
            ]
        if not detail:
            detail = "title 字段缺失、为空白或非字符串"
    return [f"{detail}；{_TITLE_PRESCRIPTION}"]


def _lint_title(project_root: Path, spec_name: str, logger) -> list:
    """SPEC 标题存在性 lint（晋升前拦截）——spec 名形态入口。

    委托 _lint_title_dir 目录形态单源（公开薄包装 lint_title /
    lint_title_dir 共用，evo-add-spec-draft-lint-precheck 1.1）；logger
    透传给判定核心（title_en 缺失告警消费，5.3）。
    """
    return _lint_title_dir(
        project_root / "spec" / "changes" / spec_name, spec_name, logger
    )


def lint_title(project_root: Path, spec_name: str, logger=None) -> list:
    """SPEC 标题存在性 lint 公开薄包装（evo-add-spec-draft-lint-precheck 1.1）。

    内部复用既有 _lint_title 实现，fail-closed 口径与 ``fix-cr-`` 豁免
    不变——此前 title lint 模块私有，deliverables/evolution 侧本地预检
    import 不到（2026-12-04 build-ablation-eval-harness 漏 title 要到晋升
    端才暴露即此结构性缺口）。未注册草稿目录
    （.fenix/evolution/drafts/<id>/ 等）用目录形态 lint_title_dir。
    """
    return _lint_title(project_root, spec_name, logger)


def lint_title_dir(spec_dir: Path, spec_name: str = "", logger=None) -> list:
    """SPEC 标题存在性 lint 公开薄包装（目录形态，evo-add-spec-draft-lint-precheck 1.1）。

    对任意 SPEC 目录（含尚未注册的机器草稿目录）执行与晋升端同款判定；
    ``spec_name`` 仅参与 ``fix-cr-`` 前缀豁免判定，缺省取目录名——code-fix
    草稿目录名（fix-cr-<slug>.<pid>.<ts>）以 fix-cr- 开头，豁免语义与晋升
    端一致；evo 草稿目录名（条目 id）不含该前缀，title 照常强制（起草契约
    ``title_cn`` 为 MUST 提供字段，agents/evolution.md）。logger 透传判定
    核心（title_en 缺失告警消费，add-locale-driven-artifacts-and-titles 5.3）。
    """
    d = Path(spec_dir)
    return _lint_title_dir(d, spec_name or d.name, logger)


# SPEC locale 取值违规处方（add-spec-level-locale-override 2.1，对齐 D5
# 「违规消息即处方」纪律——不留零解释 pending）：内嵌三条自愈路径（改值/
# 删除行），零上下文可整改。
_LOCALE_PRESCRIPTION = (
    "处方：将该 SPEC .spec.yaml 的 locale 行取值改为 zh 或 en，或删除该行"
    "（缺失合法，读侧回退项目 locale），保存后由 30 分钟周期扫描自动重试"
    "晋升即通过（SPEC 级产物语言：add-spec-level-locale-override D4）"
)


def _lint_locale_dir(spec_dir: Path, logger=None) -> list:
    """SPEC locale 取值 lint 判定核心（目录形态，add-spec-level-locale-override 2.1）。

    D4「只校验取值，不校验存在」：``locale`` 缺失合法（零迁移——存量 SPEC
    行为不变，读侧 read_spec_locale 对缺失回退项目 locale）；出现时取值必须
    为 ``zh`` / ``en``（白名单单源 core.spec_mode.VALID_SPEC_LOCALES，与读侧
    同源），白名单外记一条违规并附处方。lint 是写侧硬门：读侧对非法值容错
    放行（回退项目 locale），写侧晋升拦截防错误值静默漂在 .spec.yaml 里。

    fail-closed 取向对齐 _lint_title_dir（本门职责正是兜住读侧证明不了的
    形态），但空放面刻意收窄：文件缺失 / YAML 解析失败 / 顶层非映射**不**
    在此门记违规——title 门对同形态已产出违规（文件缺失另有晋升入口 1.5 步
    目录拦截），locale 门对「读不出映射」空放等价于「locale 缺失＝不覆盖」
    语义成立，避免同文件损坏产出双份同因违规。``fix-cr-`` 前缀豁免不设：
    code-fix 程序化模板生成的 .spec.yaml 不写 locale 行（缺失即通过），
    程序化通道不产出自由文本取值，无豁免必要。
    """
    yaml_path = Path(spec_dir) / ".spec.yaml"
    if not yaml_path.is_file():
        return []
    data = None
    try:
        import yaml

        data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — 解析失败按「locale 未声明」空放（见 docstring）
        return []
    if not isinstance(data, dict) or "locale" not in data:
        return []
    from core.spec_mode import VALID_SPEC_LOCALES

    if data.get("locale") in VALID_SPEC_LOCALES:
        return []
    detail = (
        f".spec.yaml 的 locale 字段取值 {data.get('locale')!r} 非法"
        "（仅接受 zh / en）"
    )
    return [f"{detail}；{_LOCALE_PRESCRIPTION}"]


def _lint_locale(project_root: Path, spec_name: str, logger) -> list:
    """SPEC locale 取值 lint（晋升前拦截）——spec 名形态入口。

    委托 _lint_locale_dir 目录形态单源（公开薄包装形态对齐 _lint_title）；
    SPEC 目录缺失返回空列表（目录缺失由晋升入口 1.5 步拦截，同 title 门
    口径，不重复产出违规条目）。logger 形参仅为调用面形状一致保留（本门
    无 warning 分支）。
    """
    return _lint_locale_dir(project_root / "spec" / "changes" / spec_name)


def lint_locale_dir(spec_dir: Path, logger=None) -> list:
    """SPEC locale 取值 lint 公开薄包装（目录形态）。

    对任意 SPEC 目录（含尚未注册的机器草稿目录）执行与晋升端同款判定，
    形态对齐 lint_title_dir（后续起草预检纳入时零改造复用）。
    """
    return _lint_locale_dir(Path(spec_dir))


def _lint_integration_verify_dir(spec_dir: Path, logger) -> list:
    """integration_verify 声明值布尔校验核心（目录形态单源，add-integration-verify）。

    `.spec.yaml` 声明 ``integration_verify`` 时值 MUST 为布尔——非法值（字符串
    "yes"/"true"、数字等）在提升预检报错阻止提升（spec「非法声明值提升预检
    报错」）。声明值校验单源在 core.integration_verify.validate_declaration_value
    （与读侧 spec_declares_integration_verify 的严格 ``is True`` 判定双保险）；
    本函数只做机械网取，形态对齐 _lint_title 的 fail-closed（校验器异常按
    违规处理不放行——放行等于门空转）。未声明（键缺失）返回空列表零影响。
    ``.spec.yaml`` 读侧语义与 core.integration_verify.read_spec_declaration
    同形（文件缺失/YAML 解析失败/顶层非映射按未声明返回空——结构损坏面由
    title lint 覆盖，不重复产出违规）。
    """
    spec_dir = Path(spec_dir)
    if not spec_dir.is_dir():
        return []
    lg = logger if logger is not None else _NULL_LOGGER
    try:
        yaml_path = spec_dir / ".spec.yaml"
        if not yaml_path.is_file():
            return []
        import yaml

        try:
            data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — 解析失败按未声明返回空（读侧同形）
            return []
        if not isinstance(data, dict):
            return []
        from core.integration_verify import validate_declaration_value

        msg = validate_declaration_value(data.get("integration_verify"))
        return [msg] if msg else []
    except Exception as e:  # noqa: BLE001 — 校验器故障按违规处理（fail-closed）
        lg.warning(
            "pm_engine",
            f"integration_verify 声明校验异常 '{spec_dir.name}'（按违规处理）: {e}",
        )
        return ["integration_verify 声明校验执行失败，请人工核对该行写法"]


def _lint_integration_verify(project_root: Path, spec_name: str, logger) -> list:
    """integration_verify 声明值布尔校验（晋升前拦截，add-integration-verify）。

    spec 名形态入口，委托 _lint_integration_verify_dir 目录形态单源
    （公开薄包装 lint_integration_verify_dir 共用，evo-add-spec-draft-lint-precheck
    1.2）；未声明（键缺失）返回空列表零影响。
    """
    return _lint_integration_verify_dir(
        project_root / "spec" / "changes" / spec_name, logger
    )


def lint_integration_verify_dir(spec_dir: Path, logger=None) -> list:
    """integration_verify 声明值 lint 公开薄包装（目录形态，
    evo-add-spec-draft-lint-precheck 1.2）。

    对任意 SPEC 目录（含尚未注册的机器草稿目录）执行与晋升端同款声明值
    校验；``logger=None`` 时异常分支走静默兜底（违规条目照常返回，仅日志
    面缺席）。
    """
    return _lint_integration_verify_dir(spec_dir, logger)


def should_skip_review(project_root: Path, spec_name: str, config: dict, logger) -> bool:
    """评审跳过判定：四项全部命中才跳过。

    1. `.spec.yaml` 的 `mode` 为 `fast-track`
    2. `specs/` 下的能力目录数 ≤ 1
    3. `tasks.md` 的 Deliverables 声明段条目数 ≤ 3
       （例外：空声明段（0 条）按不满足处理，仍走评审）
    4. SPEC 名 MUST NOT 以 `evo-` 开头

    字段缺失时保守取「不跳过」。gates.spec_review_mode: never 时恒返回跳过。
    """
    # gates.spec_review_mode: never 时直接跳过
    try:
        from core.config import ConfigLoader

        mode = ConfigLoader.get_spec_review_mode(config)
    except Exception as e:
        # ConfigLoader 导入/判定异常：保守不跳过评审，不让异常沿
        # promote_drafted 传播中断晋升链
        logger.warning(
            "pm_engine",
            f"评审跳过判定异常 '{spec_name}'（保守不跳过评审）: {e}",
        )
        return False
    if mode == "never":
        return True

    spec_dir = project_root / "spec" / "changes" / spec_name
    if not spec_dir.is_dir():
        return False

    # 1. 检查 mode（走 core.spec_mode 单点，与引擎/派发/守卫读 mode 口径统一；
    #    文件缺失/无 mode 字段/值非法/解析失败一律回退 "full"，即保守不跳过评审）
    try:
        from core.spec_mode import read_spec_mode

        if read_spec_mode(project_root, spec_name) != "fast-track":
            return False
    except Exception as e:
        # .spec.yaml 读取异常：保守不跳过评审，不让异常沿 promote_drafted
        # 传播中断晋升链
        logger.warning(
            "pm_engine",
            f".spec.yaml 读取/解析异常 '{spec_name}'（保守不跳过评审）: {e}",
        )
        return False

    # 2. 能力目录数 ≤ 1
    specs_dir = spec_dir / "specs"
    if specs_dir.is_dir():
        try:
            cap_dirs = [d for d in specs_dir.iterdir() if d.is_dir()]
        except OSError:
            # is_dir 判定后目录被并发删除（归档/清理）：保守不跳过评审，
            # 不让异常沿 promote_drafted 传播中断晋升链
            logger.warning(
                "pm_engine",
                f"specs 目录枚举竞态（被并发删除？）'{spec_name}'（保守不跳过评审）",
            )
            return False
        if len(cap_dirs) > 1:
            return False
    else:
        # 没有 specs 目录，视为 0 个能力目录，满足条件
        pass

    # 3. Deliverables 声明段条目数 ≤ 3（复用 core.deliverables 权威解析：
    #    声明段定位/条目计数单点在 extract_declared_entries，勿维护第二份
    #    围栏解析——按全文首个 yaml 围栏计数会与 `## Deliverables` 段定位
    #    口径漂移：前部其他围栏恰含 ≤3 条 `- path:` 而真实声明段 >3 条时，
    #    会误判满足本条件跳过评审）
    try:
        from core.deliverables import extract_declared_entries

        entries = extract_declared_entries(spec_dir)
    except Exception as e:
        # 解析异常（异常形态 tasks.md）：保守不跳过评审，不让异常沿
        # promote_drafted 传播中断晋升链
        logger.warning(
            "pm_engine",
            f"Deliverables 声明段解析异常 '{spec_name}'（保守不跳过评审）: {e}",
        )
        return False
    if not entries:
        return False
    if len(entries) > 3:
        return False

    # 4. SPEC 名不以 evo- 开头
    if spec_name.startswith("evo-"):
        return False

    return True
