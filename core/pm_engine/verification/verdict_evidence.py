"""core.pm_engine.verification.verdict_evidence — 裁决证据/重合成族（refactor-verification-module D2）。

从 VerificationPipeline 摘出的裁决证据校验（_verify_verdict_evidence / violations）、
重合成指令读写（resynthesis 族 9 项）、裁决采纳记账、verdict 缓存持久化、
verified 结果持久化门禁。纯结构搬移，零行为变化。

本模块 MUST NOT `import _legacy`（D2b 规则 1：门面依赖以显式 `pipeline` 参数注入）。
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from core.agent_runner.runner import FROZEN_TERMINATED_ERROR_PREFIX
from core.fs_utils import atomic_write_text, with_file_lock
# verify-progress 路径成分净化单源（code-review item 9665956bd581）：本模块
# spec 目录派生与 judge_files / 引擎写侧同走 safe_component。path_safety 只
# 依赖标准库、不反向依赖，模块级导入无环。
from core.verify_engine.path_safety import safe_component

from typing import Optional


def _run_attribution_gate(pipeline, spec_name: str, report: dict, lane_label: str):
    """归因分级门（add-verdict-credibility-gate / design D2）——三处轮次共用助手。

    首轮（``_verify_verdict_evidence``）/ 重试轮 / 重合成轮（``_handle_scenario_requeue``
    回灌）在同一入口位执行（非旁路）：框架侧机械计算 attribution_level，白屏
    方向约束强制改写分类；批量归因查重拒绝硬编码套用；跨轮缓存归因打新鲜度标
    （design D3 / Task 3.1）。全部发生在报告落盘/打回上下文组装前。查重前先做
    引擎级联标记结构化透传（add-attribution-dedup-cascade-exemption 1.0，
    ``merge_engine_cascade_markers``），豁免命中时记 info 日志留痕（1.2，豁免=
    无 violations，不走拒绝收口链）。

    ``lane_label`` 为轮次标签（首轮 ``" "`` / ``"（重试轮）"`` / ``"（重合成）"``），
    仅用于日志前缀，保持各轮次既有文案不变。

    Returns:
        ``check_batch_attribution_dedup_scenario`` 的查重结果；分级计算自身
        异常时返回 None（→ 调用方走既有「跳过分级照常采纳」语义）；结果
        非 dict 非 None（契约违约形态）同样归一为 None（同上语义）。查重门
        本体与分级共用同一 try、同一 fail-open 出口（code-review
        db86e983a4fa）：查重门自身抛异常同样返回 None 按「跳过照常采纳」
        放行——与下方缓存打标的单独兜底不同，不折算独立失败；「宁可不推进
        也不带病采纳」仅约束拒绝收口自身异常，不适用于查重门计算异常。跨轮
        缓存打标（load_verdict_cache/tag_cached_attributions）失败仅记
        warning，dedup 照常返回。查重拒绝收口 MUST 由调用方在分级 try 之外
        执行（code-review ab428d7a4e07）。
    """
    try:
        from core.verdict_check import (
            validate_attribution_levels,
            enforce_blank_screenshot_direction,
            check_batch_attribution_dedup_scenario,
            merge_engine_cascade_markers,
            load_verdict_cache,
            tag_cached_attributions,
        )

        validate_attribution_levels(report)
        # 白屏方向约束：blank_screenshot 标签强制 env 方向
        for sc in report.get("scenarios") or []:
            if not isinstance(sc, dict):
                continue
            new_cls = enforce_blank_screenshot_direction(sc)
            if new_cls:
                old_cls = sc.get("classification")
                sc["classification"] = new_cls
                sc["blank_direction_forced"] = True
                # 门禁改写哨兵（code-review item 30bb5f1fcd28）：标记 report
                # 已被门禁原地改写，供 _adopt_report 把「发生改写」纳入写回
                # 条件——首轮合规路径 save_on_corrected_only=True 只认
                # mapping["corrected"]，而 env 方向不触发任何 status 映射改写，
                # 缺此哨兵时改写只留内存/日志，report.json 保留原分类，本轮
                # 后续处置链（_read_verdict / 报告渲染 / env 校验）全部看不到。
                report["_gate_mutated"] = True
                pipeline._context.logger.info(
                    "pm_engine",
                    f"白屏方向约束{lane_label}'{spec_name}' 场景 "
                    f"{sc.get('scenario_id')}: classification "
                    f"'{old_cls}' → '{new_cls}'（blank_screenshot 标签强制 env 方向）",
                )
        # 批量归因查重：≥3 场景逐字相同 → 场景级判定（add-judge-
        # incremental-attribution 2.1：命中重复的归因置 requeue 待回炉，
        # 非重复置 accept 保留；MUST NOT 因子集重复废弃整轮归因）。
        # 查重前先做引擎级联标记的结构化透传（add-attribution-dedup-cascade-
        # exemption 1.0）：按 scenario_id 把引擎执行结果条目的 dependency_skipped/
        # skipped_depends_on 合并进 report 场景条目（归一为 gate-owned 豁免判据
        # 键）——该标记由引擎在执行期结构化写入（engine.py 合成条目），judge
        # 裁决条目不含可靠副本，不透传则级联豁免恒不命中。豁免判据只认框架
        # 本次合并的标记（merge 侧全量重算覆写），judge 自行申报的同名字段
        # 不作为豁免依据。
        merge_engine_cascade_markers(report)
        dedup = check_batch_attribution_dedup_scenario(report)
    except Exception as e:
        # 归因分级自身异常不阻断既有裁决链（分级是附加治理，宁可缺失
        # 也不让增强流程因治理代码崩溃——judge 正常裁决继续）
        pipeline._context.logger.warning(
            "pm_engine",
            f"归因分级校验异常跳过{lane_label}'{spec_name}'"
            f"（不阻断裁决）: {type(e).__name__}: {e}",
        )
        return None
    # [fenix-code-fix:6965388a9c22] 形态归一（与 _parse_resynthesis_counts 的
    # isinstance(prior, dict) 防御先例同口径）：查重结果非 dict 非 None（契约
    # 违约，如 list）时记 WARNING 返回 None，走既有「跳过分级照常采纳」语义
    # ——不以裸形态流向各查重拒绝门的 dedup.get(...)（L181 位于 try 之外），
    # 否则 AttributeError 会从 _verify_verdict_evidence 裸外溢（engine 层
    # except 降级旧版 verifier、整体旁路查重门）。
    if dedup is not None and not isinstance(dedup, dict):
        pipeline._context.logger.warning(
            "pm_engine",
            f"批量归因查重结果形态异常跳过{lane_label}'{spec_name}'"
            f"（非 dict，按跳过分级照常采纳）: {type(dedup).__name__}",
        )
        return None
    # env 归因证据门（evo-env-attribution-evidence-gate 2.1）：env 分类且
    # 双要件（量测+窗外对照）缺失的非 PASS 场景并入查重拒绝子集，走既有
    # 回炉重检闭环。独立 try：证据门失败只记 warning、dedup 照常返回
    # （与下方豁免留痕/缓存打标段同口径，不因附加治理失败丢弃查重结果）。
    try:
        _merge_env_evidence_gate_rejections(pipeline, spec_name, report, dedup, lane_label)
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"env 归因证据门校验异常跳过{lane_label}'{spec_name}'"
            f"（不阻断裁决链，查重结果照常消费）: {type(e).__name__}: {e}",
        )
    # 豁免决策留痕（add-attribution-dedup-cascade-exemption 1.2）：豁免=
    # 无 violations、不触发拒绝收口链 _rejection_closure（仅对 violations
    # 非空执行），留痕只走 info 日志与查重结果豁免段（组清单＋原因），
    # 与既有违规 reason 体系区分，可事后审计豁免是否被滥用。
    # 留痕是纯日志环节，单独兜住只记 warning：其失败 MUST NOT 丢弃已算出的
    # dedup（与下方缓存打标段同口径，code-review item 2b2f709eafe4）。
    try:
        for exemption in (dedup or {}).get("exemptions") or []:
            pipeline._context.logger.info(
                "pm_engine",
                f"批量归因查重豁免{lane_label}'{spec_name}': "
                f"{exemption.get('reason')}，场景 "
                f"{', '.join(exemption.get('scenario_ids') or [])}",
            )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"批量归因查重豁免留痕异常{lane_label}'{spec_name}'"
            f"（纯日志失败，查重结果照常返回）: {type(e).__name__}: {e}",
        )
    # 跨轮缓存归因打标（design D3）是纯效率增益：其失败 MUST NOT 丢弃已
    # 算出的 dedup（查重可能已判拒绝，按「dedup=None 跳过分级照常采纳」
    # 返回会静默放行带病采纳、查重门失效）——单独兜住只记 warning，dedup
    # 照常返回给调用方执行拒绝收口（缓存打标失败只影响效率不影响查重正确性）。
    try:
        cache = load_verdict_cache(pipeline._context.project_root, spec_name)
        tagged = tag_cached_attributions(report, cache, spec_name)
        if tagged:
            pipeline._context.logger.info(
                "pm_engine",
                f"跨轮缓存归因打标{lane_label}'{spec_name}': "
                f"{len(tagged)} 个场景带 cached_from_previous_round 标",
            )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"跨轮缓存归因打标异常{lane_label}'{spec_name}'"
            f"（仅效率增益失败，查重结果照常返回）: {type(e).__name__}: {e}",
        )
    return dedup


def _env_gate_missing_label_list(missing: list) -> list:
    """证据门缺失要件字段名 → 中文标签列表（映射单一出处，逐字段不拆碎）。"""
    from core.verify_engine.judge_files import (
        ATTRIBUTION_MEASUREMENT_REFS_FIELD,
        ATTRIBUTION_CONTROL_SAMPLES_FIELD,
    )

    labels = []
    for m in missing or []:
        if m == ATTRIBUTION_MEASUREMENT_REFS_FIELD:
            labels.append("可复核环境量测")
        elif m == ATTRIBUTION_CONTROL_SAMPLES_FIELD:
            labels.append("验证窗口外对照样本")
        else:
            labels.append(str(m))
    return labels


def _env_gate_missing_labels(missing: list) -> str:
    """证据门缺失要件字段名 → 中文标签串（日志/条目注记共用，防文案漂移）。"""
    return "、".join(_env_gate_missing_label_list(missing))


def _merge_env_evidence_gate_rejections(
    pipeline, spec_name: str, report: dict, dedup, lane_label: str
) -> None:
    """env 归因证据门拒绝并入查重结果（evo-env-attribution-evidence-gate 2.1）。

    对 report 中 env 分类、证据门（``judge_env_evidence_gate``：量测+窗外
    对照双要件）不过的非 PASS 场景，把其 id 并入查重结果的 requeue 子集
    （violations + requeue_ids + counts + ok=False 同步改写）——降级条目由此
    流入既有回炉重检闭环（``_handle_scenario_requeue`` → 回炉清单 → 轻量
    重合成 → 回灌校验链），不触发豁免握手、不以 env-accept 语义收尾。三处
    轮次共用 ``_run_attribution_gate`` 入口，重合成轮回灌即对补充证据后的
    归因重新评估（满足条件才 accept）。

    级联豁免场景（引擎合成条目，``ENGINE_CASCADE_EXEMPT_KEY`` 在位）不参与
    证据门——其归因非 judge 产出（统一模板、无证据文本），豁免语义下
    MUST NOT 被回炉重写（add-attribution-dedup-cascade-exemption 1.2）。

    调用方以独立 try 包裹：证据门自身失败只记 warning、dedup 照常返回
    （与豁免留痕/缓存打标段同口径，附加治理失败 MUST NOT 丢弃既有查重
    结果）；dedup 为 None（分级已 fail-open）时原地返回。
    """
    from core.verify_engine.judge_files import judge_env_evidence_gate
    from core.verdict_check import ENGINE_CASCADE_EXEMPT_KEY

    if dedup is None or not isinstance(dedup, dict):
        return
    gate_ids: list = []
    missing_labels: list = []
    for sc in report.get("scenarios") or []:
        if not isinstance(sc, dict):
            continue
        if sc.get("status") in ("pass", "passed"):
            continue
        if sc.get(ENGINE_CASCADE_EXEMPT_KEY) is True:
            continue
        if str(sc.get("classification") or "") != "env":
            continue
        gate_ok, missing = judge_env_evidence_gate(sc)
        if gate_ok:
            continue
        sid = str(sc.get("scenario_id") or sc.get("id") or "")
        if not sid:
            continue
        gate_ids.append(sid)
        # 直接迭代原始缺失列表映射判重（code-review item fa0a0de6ad60）：
        # 不经「拼接再 split」往返——字段名或兜底标签含「、」时会被拆碎
        # 污染违规文案，映射单一出处也随之失效。
        for label in _env_gate_missing_label_list(missing):
            if label and label not in missing_labels:
                missing_labels.append(label)
    if not gate_ids:
        return
    existing_requeue = {str(s) for s in (dedup.get("requeue_ids") or [])}
    # [fenix-code-fix:a7be0633e789] 分账只记净增场景（先前不在查重
    # requeue_ids 中的证据门降级 id）：若收录与查重 requeue 的交集，
    # _handle_scenario_requeue 会把交集整体归入证据门侧——查重驱动子集
    # 100% 重复且恰全部缺证时 non_gate_total 归零，design D3 的「回炉子集
    # =全量 100% 重复（模板化硬编码）」error 日志永不命中，整轮被误记为
    # 「env 证据门降级」形态（审计/升级文案失真）。净增口径使 is_full
    # 基于真正的查重驱动子集，与下方 requeue_ids 的净增并集口径一致；
    # 交集场景的双因可见性由条目 gate_note 与上方 gate_ids 留痕日志承担。
    dedup["env_gate_requeue_ids"] = [s for s in gate_ids if s not in existing_requeue]
    dedup["requeue_ids"] = list(dedup.get("requeue_ids") or []) + [
        s for s in gate_ids if s not in existing_requeue
    ]
    accept_ids = [
        s for s in (dedup.get("accept_ids") or []) if s not in set(gate_ids)
    ]
    dedup["accept_ids"] = accept_ids
    counts = dedup.get("counts")
    if isinstance(counts, dict):
        counts["requeue"] = len(dedup["requeue_ids"])
        counts["accept"] = len(accept_ids)
        counts["total"] = len(accept_ids) + len(dedup["requeue_ids"])
    dedup["violations"] = list(dedup.get("violations") or []) + [
        {
            "scenario_ids": gate_ids,
            "reason": (
                "env 归因证据门未过（缺"
                + "、".join(missing_labels)
                + "）——env accept 须附可复核环境量测与验证窗口外对照样本，"
                "回炉补充证据后重新归因"
            ),
        }
    ]
    dedup["ok"] = False
    pipeline._context.logger.warning(
        "pm_engine",
        f"env 归因证据门降级{lane_label}'{spec_name}'：场景 "
        f"{', '.join(gate_ids)} 缺{'、'.join(missing_labels)} — 并入回炉子集，"
        f"不落 env-accept（宁重检不误 accept）",
    )


def _iter_violation_dicts(violations) -> list:
    """violations 清单元素形态过滤单点：非 dict 元素跳过（fail-open）。

    同源 violations 清单在本模块多处消费（告警 evidence / 拒绝收口日志 /
    升级 error 摘要 / violations_entries 构造），统一经此过滤后再取字段：
    非 dict 元素不得以 ``v.get`` 裸外溢 AttributeError（_verdict_violations_
    evidence 先例口径；拒绝收口链上的消费点异常会沿 _rejection_closure 的
    try 折算为 cause=requeue_error，spec 反复停滞到 stuck 兜底）。
    """
    return [v for v in (violations or []) if isinstance(v, dict)]


def _normalized_violation_entries(violations) -> list:
    """violations 清单 → violations_entries 归一构造单点（防两份拷贝漂移）。

    [fenix-code-fix:cb4b1b577e33] ``_handle_attr_dedup_rejection`` 与
    ``_handle_scenario_requeue`` 原各持一份「scenario_ids 逐元素 str 化 +
    reason str 化」的条目键集构造近逐字拷贝，键集或归一口径单侧调整会让
    整批路径与场景级路径落盘的驳回清单键集静默漂移（重试 prompt 注入段
    按键取值时单侧读空），收敛本助手防只改其一（与本文件
    _truncated_violation_view/_parse_resynthesis_counts/
    _clear_verdict_injection_files 的近逐字拷贝收口先例同由）。

    Returns:
        list[dict]，每条固定键集 ``{"scenario_ids": [str, ...],
        "reason": str}``；元素形态经 ``_iter_violation_dicts`` 过滤
        （非 dict 跳过，不以 v.get 裸外溢 AttributeError）。
    """
    return [
        {
            "scenario_ids": [str(s) for s in (v.get("scenario_ids") or [])],
            "reason": str(v.get("reason") or ""),
        }
        for v in _iter_violation_dicts(violations)
    ]


def _truncated_violation_view(violations: list, cap: int = 20) -> "tuple[list, str]":
    """违规摘要截断单点：取前 cap 条 dict 元素 + 超量注明（截断同口径单源）。

    [fenix-code-fix:f3722c91f574] ``_verdict_violations_evidence``（告警
    evidence）与 ``_escalate_dedup_resynthesis``（升级 error）原各持一份
    「前 20 条 + ``violations_truncated=20/<总数>`` 注明」近逐字拷贝（后者
    注释自称与前者的截断口径一致），截断阈值或注明格式单侧调整会静默漂移，
    收敛本助手防只改其一（与本文件 _parse_resynthesis_counts/
    _clear_verdict_injection_files 的近逐字拷贝收口先例同由）。逐条拼装
    格式两处消费面本就不同（evidence 带 scenario_id、error 摘要带
    per-reason 160 截断），仍由调用方各自渲染。

    Returns:
        (shown, truncation_note)；``shown`` 为经 ``_iter_violation_dicts``
        元素过滤后的前 cap 条 dict；``truncation_note`` 为 dict 元素总数
        超 cap 时的 ``violations_truncated=<cap>/<total>`` 注明（未超为
        空串，调用方自行决定拼装位置；总数与 shown 同取过滤后 dict 元素，
        非 dict 垃圾元素不计入，防「已全部展示仍注明截断」）。
    """
    dicts = _iter_violation_dicts(violations)
    total = len(dicts)
    shown = dicts[:cap]
    note = f"violations_truncated={cap}/{total}" if total > cap else ""
    return shown, note


def _rejection_closure(
    pipeline, spec_name: str, report: dict, dedup: dict, lane_label: str
) -> dict:
    """批量归因查重拒绝统一收口（首轮/重试轮/重合成轮三处单源化，防三份拷贝漂移）。

    记录违规 → 场景级回炉闭环（``_handle_scenario_requeue``：标记 requeue/accept
    状态 + 回炉清单 → 派发重合成（仅重做 requeue 子集）→ 回灌校验；返回
    cause=pass 表示已闭环采纳）；回炉处置自身异常时折算为独立
    ``cause=requeue_error`` 失败返回（宁可不推进不带病采纳），也不得裸外溢
    （engine 层 except Exception 会降级旧版 verifier 旁路查重门）。不复用
    ``cause=batch_attribution_dedup``：该 cause 的 pipeline 消费侧基于正常
    路径语义宣称「已 blocked + admin 告警」，而异常折算路径未到达
    _escalate_dedup_resynthesis，spec 仍停留 testing——复用会让日志宣称与
    实际状态相反（code-review item 6d5db0d31b）。

    ``lane_label`` 为轮次标签（首轮 ``" "`` / ``"（重试轮）"`` / ``"（重合成轮）"``），
    仅用于日志文案，保持各轮次既有文案逐字不变（与 ``_run_attribution_gate``
    的标签约定一致）。
    """
    # [fenix-code-fix:4a5ffe0439c9] 防御取用：兜底收口自身不得因上游查重
    # 结果缺 violations 键裸外溢 KeyError（与下方 except 分支同口径）；
    # 元素形态同口径过滤（_verdict_violations_evidence 先例，收编至
    # _iter_violation_dicts 单点）：非 dict 跳过，不以 v.get 裸外溢
    # AttributeError。
    for v in _iter_violation_dicts(dedup.get("violations")):
        pipeline._context.logger.error(
            "pm_engine",
            f"批量归因查重拒绝采纳{lane_label}'{spec_name}': {v.get('reason')}",
        )
    try:
        return pipeline._handle_scenario_requeue(spec_name, report, dedup)
    except Exception as requeue_err:
        pipeline._context.logger.error(
            "pm_engine",
            f"查重拒绝回炉处置异常{lane_label}'{spec_name}'（按查重拒绝失败返回，"
            f"不采纳）: {type(requeue_err).__name__}: {requeue_err}",
        )
        return {
            "ok": False,
            "cause": "requeue_error",
            "violations": dedup.get("violations") or [],
            "dispatch_error": f"{type(requeue_err).__name__}: {requeue_err}",
        }


def _dispatch_failure_result(
    pipeline, spec_name: str, re_judge, violations: list, lane_label: str
) -> dict:
    """重试轮/重合成轮 judge 派发失败三分支统一收口（fix-verdict-retry-misattribution）。

    原两份近逐字拷贝（重试轮/重合成轮）单源化防漂移：frozen 拦截 → 让位
    （dispatch_frozen，不写 blocked 不发告警；覆盖两种独立形态——在飞冻结
    终止 frozen_terminated 属性与派发门 FROZEN_TERMINATED_ERROR_PREFIX 拒绝，
    与 pipeline.py 对同一 AgentRunResult 的处置口径一致）；取消旗标拦截 →
    同语义让位（dispatch_cancelled）；其它派发失败（网关拒绝/预算闸门等）→
    dispatch_failed 温和处置，不得冒充「二次违反证据契约」。

    ``lane_label`` 为日志前缀词（"裁决重试" / "重合成"），保持各轮次既有
    文案逐字不变；frozen 门/cancel 旗标判据与 runner.py 门共用导出常量。
    """
    # 在飞冻结终止形态（code-review item 2d2d55f0e951）：judge run 在飞期间
    # 被冻结终止且 error 未带前缀时，若只查 FROZEN_TERMINATED_ERROR_PREFIX
    # 会落入 dispatch_failed，使 _handle_verdict_evidence_rejection 向已被
    # 人工接管的 frozen spec 写 error——违背「frozen 门/取消旗标 = 人工已
    # 接管：零写入」的让位语义。与 pipeline.py 同口径：属性用 `is True`
    # 判定（防 MagicMock 替身自动生成 truthy 属性误判）。
    if getattr(re_judge, "frozen_terminated", False) is True:
        pipeline._context.logger.info(
            "pm_engine",
            f"{lane_label} judge run 因 spec 冻结被终止 '{spec_name}'"
            f"（人工已接管，让位不写状态）: {re_judge.error or ''}",
        )
        return {
            "ok": False,
            "cause": "dispatch_frozen",
            "violations": violations,
            "dispatch_error": re_judge.error,
        }
    if (re_judge.error or "").startswith(FROZEN_TERMINATED_ERROR_PREFIX):
        pipeline._context.logger.info(
            "pm_engine",
            f"{lane_label} judge 派发被 frozen 门拦截 '{spec_name}'"
            f"（人工已冻结，让位不写状态）: {re_judge.error}",
        )
        return {
            "ok": False,
            "cause": "dispatch_frozen",
            "violations": violations,
            "dispatch_error": re_judge.error,
        }
    # 判定用 `is True`（code-review item 2d2d55f0e951：与 pipeline.py 及上方
    # frozen_terminated 同口径，防 MagicMock 替身自动生成 truthy 属性误判让位）。
    if getattr(re_judge, "cancelled", False) is True:
        pipeline._context.logger.info(
            "pm_engine",
            f"{lane_label} judge 派发被取消旗标拦截 '{spec_name}'"
            f"（run 已人工取消，让位不写状态）: {re_judge.error}",
        )
        return {
            "ok": False,
            "cause": "dispatch_cancelled",
            "violations": violations,
            "dispatch_error": re_judge.error,
        }
    pipeline._context.logger.warning(
        "pm_engine",
        f"{lane_label} judge 派发失败 '{spec_name}': {re_judge.error}",
    )
    return {
        "ok": False,
        "cause": "dispatch_failed",
        "violations": violations,
        "dispatch_error": re_judge.error,
    }


def _dispatch_judge(pipeline, spec_name: str, violations: list, lane_label: str):
    """judge 派发壳单源（verdict-retry 轮 / 重合成轮共用）：try run_planner →
    except 折算 dispatch_exception → None 契约违约早退 → not success 走
    _dispatch_failure_result 三分支让位。

    返回二态：派发成功 → AgentRunResult（调用方继续 load_report 校验链）；
    任一失败分支 → 失败 result dict（调用方原样早退——禁止继续 load_report
    复读上一轮旧 report.json，复读会把旧违规误判为「本轮仍不合规」假 ERROR
    并触发 blocked 处置；是否写 blocked 由调用方按 cause 决定）。
    ``lane_label`` 为日志前缀词（"裁决重试" / "重合成"），保持各轮次既有
    文案逐字不变。
    """
    try:
        re_judge = pipeline._pm.agent_runner.run_planner(spec_name, "judge")
    except Exception as e:
        # dispatch_exception：run_planner 抛异常 → 立即早退。（run_planner
        # 违反契约返回 None 的形态见下方分支）
        pipeline._context.logger.warning(
            "pm_engine",
            f"{lane_label} judge 异常 '{spec_name}': {e}",
        )
        return {
            "ok": False,
            "cause": "dispatch_exception",
            "violations": violations,
            "dispatch_error": str(e),
        }
    if re_judge is None:
        # run_planner 违反类型契约返回 None（区别于上方抛异常形态）：与异常
        # 分支同处置立即早退。
        pipeline._context.logger.warning(
            "pm_engine",
            f"{lane_label} judge 返回 None '{spec_name}'（run_planner 违反契约）",
        )
        return {
            "ok": False,
            "cause": "dispatch_exception",
            "violations": violations,
            "dispatch_error": "run_planner returned None",
        }
    if not re_judge.success:
        # frozen 门拦截 / 取消旗标拦截 / 其它派发失败三种让位处置与重试轮/
        # 重合成轮共用 _dispatch_failure_result 单源实现（frozen 判据与
        # runner.py 门共用导出常量）。
        return _dispatch_failure_result(
            pipeline, spec_name, re_judge, violations, lane_label
        )
    return re_judge


def _adopt_report(
    pipeline,
    spec_name: str,
    report: dict,
    lane_label: str,
    correction_log=None,
    save_on_corrected_only: bool = False,
) -> dict:
    """合规采纳收口统一助手（重试轮/重合成轮两份近逐字拷贝单源化）。

    清 violations/resynthesis_directive/requeue_manifest → 状态映射重写
    （enforce_status_mapping）→ 裁决缓存（_persist_verdict_cache，须在映射
    重写后用改写后的 report 落盘，code-review 26df5abd709d）→
    save_report（写回失败记 warning 非阻塞）→ 逐条映射改写日志 → 返回
    cause=pass 采纳结果。

    ``lane_label`` 为映射日志前缀词（"裁决重试" / "重合成采纳"），保持各轮次
    既有文案逐字不变；轮次专属收尾日志（如重合成轮「产物合规」warning）由
    调用方在 return 前补打，次序与既有路径一致。

    ``correction_log`` 为可选的逐条改写日志回调（入参为 mapping["corrected"]
    单条目，返回完整文案）：缺省用 ``{lane_label}后映射强制重写`` 模板；
    首轮合规路径传入既有「裁决映射强制重写 …（含 classification）」文案，
    保持首轮日志逐字不变（code-review 5c68aa4d6b82：采纳收口三处单源）。

    ``save_on_corrected_only`` 为真时仅「映射确有改写或归因分级门发生改写
    （_gate_mutated 哨兵，如白屏方向约束强制 env）」才写回 report.json
    （首轮既有行为「无改写零写入」的扩展，code-review item 30bb5f1fcd28：
    门禁改写 MUST 落盘，否则磁盘态与采纳分类不一致）；缺省 False 恒写回
    （重试轮/重合成轮既有行为：回灌产物连同分级门改写一并落盘）。
    """
    from core.verdict_check import enforce_status_mapping, save_report

    # 摘除门禁改写哨兵（30bb5f1fcd28）：哨兵只作本轮写回判定用，MUST NOT
    # 随 report 落进裁决缓存/磁盘——摘除先于 _persist_verdict_cache 与
    # save_report。
    gate_mutated = bool(report.pop("_gate_mutated", False))
    pipeline._clear_verdict_violations(spec_name)
    pipeline._clear_resynthesis_directive(spec_name)
    pipeline._clear_requeue_manifest(spec_name)
    mapping = enforce_status_mapping(report)
    # 缓存在映射重写后落盘（code-review 26df5abd709d）：enforce_status_mapping
    # 原地改写 report，「status=pass 但 classification 属 FORCE_FAILED_CLASSES」
    # 的矛盾场景须以改写后的 failed 入缓存，不得先以 PASS 条目（四元组齐全）
    # 落进缓存、靠读侧上轮 report 复核兜底。
    pipeline._persist_verdict_cache(spec_name, report)
    if mapping["corrected"] or gate_mutated or not save_on_corrected_only:
        try:
            save_report(pipeline._context.project_root, spec_name, report)
        except (OSError, TypeError, ValueError) as e:
            # save_report 清理半成品后原样上抛（含 json.dump 遇不可序列化
            # 载荷抛 TypeError/ValueError），与同文件两个写盘点及
            # core.verdict_check 原子写族同口径，维持非阻塞承诺。
            pipeline._context.logger.warning(
                "pm_engine",
                f"裁决映射重写写回失败 '{spec_name}': {e}",
            )
    for c in mapping["corrected"]:
        if correction_log is not None:
            message = correction_log(c)
        else:
            message = (
                f"{lane_label}后映射强制重写 '{spec_name}' 场景 "
                f"{c['scenario_id']}: {c['from_status']} → failed"
            )
        pipeline._context.logger.info("pm_engine", message)
    return {"ok": True, "cause": "pass", "violations": [], "dispatch_error": ""}


def _verify_verdict_evidence(pipeline, spec_name: str, retry_judge: bool = False) -> dict:
    """确定性校验裁决 report.json 的分类/证据合规，并按映射强制重写 status。

    流程（design D1-D3，fix-verdict-retry-misattribution D1）：
      1. 读 report.json（judge 应在其中增强 classification/evidence）；
      2. validate_report：每个非 PASS 场景 MUST 有合法 classification + 非空 evidence；
      3. 不合规且 ``retry_judge`` 为真 → 走既有 judge 重试一次（同 run_planner 调用），
         重试后再次校验；二次仍不合规 → 返回 ``cause=violations``（调用方
         blocked-env + 告警，与 verify-report-gate 阻断语义一致，宁可不推进也不
         带病采纳）。合规后按分类-状态映射强制重写 status（D3），原子写回
         report.json。
      4. 返回结构化结果 ``{"ok", "cause", "violations", "dispatch_error"}``：
         cause ∈ pass / violations / dispatch_frozen / dispatch_cancelled /
         dispatch_failed / dispatch_exception / report_missing /
         batch_attribution_dedup（查重拒绝且重合成预算耗尽，_escalate_dedup_
         resynthesis 已置 blocked + admin 告警）/ requeue_error（查重回炉
         闭环自身异常折算，宁可不推进不带病采纳；spec 未升级、仍 testing）。

    注意：judge 失败（process 级）已由调用方在 ``judge_result.success`` 处拦截，
    本方法只负责「judge 已成功但产物不合规」的确定性校验与重试。

    dispatch_frozen / dispatch_cancelled = 人工已接管（frozen 门/取消旗标拦截
    重试派发）→ 语义化返回供调用方静默让位（零写入零告警）；dispatch_exception
    = ``run_planner`` 抛异常立即早退，**禁止**落至 ``load_report`` 复读第一轮
    违规的旧文件（现路径假 ERROR 根除）。
    """
    from core.verdict_check import (
        validate_report,
        load_report,
    )

    report = load_report(pipeline._context.project_root, spec_name)
    if report is None:
        # 无 report.json：验证产物门禁（verify-report-gate）会兜底，此处不阻断
        # （不制造伪 violation），交由既有流程处理。
        return {"ok": True, "cause": "pass", "violations": [], "dispatch_error": ""}

    result = validate_report(report)
    if result["ok"]:
        # ── 归因分级门（add-verdict-credibility-gate / design D2）：首轮/
        # 重试轮/重合成轮三处统一走 _run_attribution_gate。dedup is None →
        # 走既有「跳过分级照常采纳」语义；只有分级算出 dedup 且判拒绝才进入
        # 下方拒绝收口（code-review ab428d7a4e07）。
        dedup = _run_attribution_gate(pipeline, spec_name, report, " ")
        # ── 批量归因查重拒绝门（在分级 try 之外，code-review ab428d7a4e07）──
        # 拒绝处置路径自身抛异常（如 resynthesis_directive 计数字段损坏时
        # int() 抛 ValueError、升级路径 update_spec 抛错）MUST NOT 被上方
        # except 吞成 warning 后落入下方清违规+落缓存+cause=pass 采纳收口
        # （否则查重拒绝的报告被静默采纳，归因门整条失效）；也不得裸外溢
        # （engine 层 except Exception 会降级旧版 verifier，整体旁路查重
        # 门）——单独 try 折算为 cause=requeue_error 失败返回（独立 cause，
        # 不复用 batch_attribution_dedup：消费侧「已 blocked」前提对异常
        # 折算路径不成立，见 _rejection_closure docstring）
        # （宁可不推进也不带病采纳）。
        # [fenix-code-fix:e19babb62b7d] ok 改 .get 防御取（与 _run_attribution_gate
        # 的 (dedup or {}).get 口径对齐）：缺 ok 键的畸形查重结果按 None 走既有
        # 「跳过分级照常采纳」语义进采纳链，不以 KeyError 裸外溢炸穿本门
        # （engine 层 except Exception 会整体降级旧版 verifier 旁路查重门）。
        if dedup is not None and dedup.get("ok") is False:
            # 场景级回炉闭环收口：与重试轮/重合成轮共用单源实现
            return _rejection_closure(pipeline, spec_name, report, dedup, " ")
        # 合规：清掉历史驳回清单（若有）后强制重写 status 映射（D3）写回
        # （采纳收口与重试轮/重合成轮共用 _adopt_report 单源实现；
        # code-review 5c68aa4d6b82 防漂移——首轮日志文案与「有改写才写回」
        # 既有行为经参数保持逐字不变）
        return _adopt_report(
            pipeline,
            spec_name,
            report,
            "裁决",
            correction_log=lambda c: (
                f"裁决映射强制重写 '{spec_name}' 场景 {c['scenario_id']}: "
                f"{c['from_status']} → failed ({c['classification']})"
            ),
            save_on_corrected_only=True,
        )

    # 一次不合规：judge 重试一次（design D2）；违规明细落盘供重试 prompt 注入
    # （report 一并传入：步骤失败型场景违规附带派生缺省清单，
    # verdict-step-failure-evidence-derivation 1.2）
    if retry_judge:
        violations_1 = result["violations"]
        pipeline._write_verdict_violations(spec_name, violations_1, report)
        # ── 轮内重裁决记账（add-verify-lane-throughput 3.1/3.2）──
        # 此路径直接 run_planner 不经 _judge_dispatch_gate，轮内计数在此记账：
        # 全为可补类型（evidence 缺失/截断）→ 证据扩充（每轮 1 次，不计重派）；
        # 否则记真实派发（轮内达阈值即由 gate 在下次派发前停派+升级）。
        retry_kind = pipeline._judge_charge_verdict_retry(spec_name, violations_1)
        # [fenix-code-fix:8c8ffb488e3a] scenario_id 收编 _iter_violation_dicts
        # 单点 + .get 防御取：非 dict 元素不再以裸键访问 TypeError 炸穿本终局
        # 分支（会绕过下方 _clear_verdict_violations 清理与结构化返回）。
        pipeline._context.logger.warning(
            "pm_engine",
            f"裁决证据分类校验未通过 '{spec_name}'（{len(violations_1)} 项，"
            f"记账={retry_kind}），重试 judge 一次："
            f"{[str(v.get('scenario_id') or v.get('id') or '?') for v in _iter_violation_dicts(violations_1)]}",
        )
        # ── 派发壳三分支（异常 / None 契约违约 / 派发失败）单源 _dispatch_judge ──
        # 成功 → AgentRunResult 继续下方校验链；任一失败 → 失败 result dict
        # 原样早退，禁止 load_report 复读第一轮违规的旧 report.json（复读会
        # 打出「重试后仍不合规」假 ERROR）；是否写 blocked 由调用方按 cause 决定。
        re_judge = _dispatch_judge(pipeline, spec_name, violations_1, "裁决重试")
        if isinstance(re_judge, dict):
            # code-review b430dc4aa9d4：重试派发失败即终局早退，上方落盘的
            # verdict_violations.json 若滞留，spec 被人工处置/下轮重验后的首
            # judge 派发经 prompt_builder._verdict_rejection_section 仍按
            # 「文件在场」注入上一 episode 的旧违规清单与「强制修复」纪律
            # （该段无新鲜度判据）——与升级点对 directive/manifest/violations
            # 三件套的同型清除纪律对齐（_escalate_dedup_resynthesis 清除点）；
            # 违规明细已随本返回 dict 交调用方按 cause 留痕，清清单不丢事实。
            # code-review 86583b22e80a：对齐 e92461050ae5 三件套同口径——此前
            # 场景级回炉 episode 若按 dispatch_failed 语义保留过 directive
            # （_handle_attr_dedup_rejection 分支），blocked 处置后残留的
            # directive/manifest 仍会锚定下一 episode 首 judge，一并补清。
            _clear_verdict_injection_files(pipeline, spec_name)
            return re_judge
        report2 = load_report(pipeline._context.project_root, spec_name)
        if report2 is None:
            # 重试成功但 report.json 不可读 → report_missing（产物丢失，非违规）
            # code-review b430dc4aa9d4：终局早退同口径清驳回清单（同上方派发
            # 失败出口——blocked 交人工后，下一 episode 首 judge 不得被旧清单
            # 「强制修复」纪律锚定）。
            # code-review 86583b22e80a：同口径补清 directive/manifest
            # （e92461050ae5 三件套纪律，理由同上方派发失败出口）。
            _clear_verdict_injection_files(pipeline, spec_name)
            return {
                "ok": False,
                "cause": "report_missing",
                "violations": violations_1,
                "dispatch_error": "",
            }
        result2 = validate_report(report2)
        if result2["ok"]:
            # ── 归因分级门（重试轮同样执行，design D2 统一入口；dedup
            # is None → 既有「跳过分级照常采纳」语义，拒绝收口在下方）──
            dedup = _run_attribution_gate(pipeline, spec_name, report2, "（重试轮）")
            # ── 批量归因查重拒绝门（在分级 try 之外，code-review ab428d7a4e07）──
            # 拒绝处置路径自身异常 MUST NOT 被上方 except 吞掉后落入下方
            # cause=pass 采纳收口（查重拒绝的报告被静默采纳）；也不得裸外溢
            # （engine 层会降级旧版 verifier 旁路查重门）——单独 try 折算为
            # cause=requeue_error 失败返回（宁可不推进不采纳；独立 cause 不
            # 复用 batch_attribution_dedup，见 _rejection_closure docstring）。
            # [fenix-code-fix:e19babb62b7d] 同首轮口径：.get 防御取 ok，缺键
            # 走「跳过分级照常采纳」，不裸取炸穿。
            if dedup is not None and dedup.get("ok") is False:
                # 场景级回炉闭环收口：与首轮/重合成轮共用单源实现
                return _rejection_closure(pipeline, spec_name, report2, dedup, "（重试轮）")
            _ret = _adopt_report(pipeline, spec_name, report2, "裁决重试")
            # 重派 run 归因带出（code-review item d1ca2a793956）：被采纳的
            # 裁决产物实由本轮重派 judge（re_judge）产出——主路径采纳尾段以
            # verdict_judge_run 记账（tester_run/trigger_run_id），不带出会
            # 错位到白跑的首轮 run（与 _read_verdict_failclosed 内部重派已
            # 修复的 1f072888eb4d 口径对齐）。
            if isinstance(_ret, dict):
                _ret["dispatch_run_id"] = getattr(re_judge, "run_id", None)
            return _ret
        # 真·二次违规（重试确实发生）：violations 携带 validate_report 原始明细，
        # 由调用方按既有语义处置（blocked + verdict_evidence_invalid 告警）。
        pipeline._context.logger.error(
            "pm_engine",
            f"裁决重试后证据分类仍不合规 '{spec_name}'："
            f"{[str(v.get('scenario_id') or v.get('id') or '?') for v in _iter_violation_dicts(result2['violations'])]}",
        )
        # code-review b430dc4aa9d4：二次违规终局返回前同口径清掉本轮落盘的
        # 驳回清单——result2 明细已随返回 dict 供调用方 blocked +
        # verdict_evidence_invalid 告警留痕（pipeline 侧
        # _verdict_violations_evidence），滞留磁盘会让下一 episode 首 judge
        # 被旧清单「强制修复」纪律锚定（同上方派发失败出口，与
        # _escalate_dedup_resynthesis 清除点对齐）。
        # code-review a72a0164a729：对齐 e92461050ae5 三件套同口径——此前
        # 若按 dispatch_failed 语义保留过 directive（_handle_attr_dedup_rejection
        # 分支），blocked 处置后残留的 directive/manifest 仍会锚定下一
        # episode 首 judge，一并补清（理由同上方两终局出口）。
        _clear_verdict_injection_files(pipeline, spec_name)
        return {
            "ok": False,
            "cause": "violations",
            "violations": result2["violations"],
            "dispatch_error": "",
        }

    # 无重试预算的首轮不合规：按 violations 处置（调用方若未显式指定
    # retry_judge，语义即「首轮已违规」）。
    return {
        "ok": False,
        "cause": "violations",
        "violations": result["violations"],
        "dispatch_error": "",
    }


# 失败历史侧车（fail_history.json，fix-verdict-retry-misattribution D6）的
# 读写/清理实现及 _FAIL_HISTORY_FILENAME 常量均归属 infra_classify.py。


def _verdict_violations_evidence(pipeline, spec_name: str, violations: list) -> str:
    """格式化 verdict_evidence_invalid 告警 evidence：携带结构化 violations 明细。

    fix-verdict-retry-misattribution D5：每条 `scenario_id + reason`，超过 20 条
    截断并注明总数——人工无需读 report.json 即可定位违规形状。
    """
    shown, truncation_note = _truncated_violation_view(violations)
    parts = [
        f"spec={spec_name}",
        f"report=spec/changes/{spec_name}/verification-report.md",
        f"violations_total={len(_iter_violation_dicts(violations))}",
    ]
    for v in shown:
        sid = v.get("scenario_id") or v.get("id") or "?"
        reason = str(v.get("reason") or "?").strip()
        parts.append(f"violation[scenario_id={sid}; reason={reason}]")
    if truncation_note:
        parts.append(truncation_note)
    return "; ".join(parts)


# ── 批量归因查重拒绝 → 重合成闭环（fix-verdict-dedup-resynthesis D1/D2）──
# 2026-09-10 事故解剖（proposal）：查重门拒绝后框架「保持 testing 等重合成」
# 但**不存在重合成回路**（不 requeue、不落盘违规清单、重试 prompt 收不到
# 查重要求）→ spec 卡 testing 170 分钟撞 stuck 阈值全量重跑。本闭环：
# 落盘违规清单 → 派发轻量重合成 judge run → 回灌同一校验入口 → 连续 2 次
# 重合成仍被拒 → blocked + admin 升级（MUST NOT 无限重试）。
_RESYNTHESIS_DIRECTIVE_FILENAME = "dedup_resynthesis_directive.json"
# 重合成预算：连续 2 轮重合成产物仍被查重拒绝 → 升级人工（design D2）。
_RESYNTHESIS_MAX_ATTEMPTS = 2


def _attach_derived_failed_assertions(report: Optional[dict], violations: list) -> list:
    """步骤失败型违规条目附派生缺省清单（verdict-step-failure-evidence-derivation 1.2）。

    对「assertion_results 空表 + 失败信号」形态场景的违规条目，附键
    ``derived_failed_assertions``（core.verdict_check.derive_default_failed_assertions
    的派生条目），随驳回清单落盘进重试 prompt——重试 judge 直接拿到应申报
    条目，而非再撞一次空表。其余形态（有引擎断言清单 / 条目无对应场景）原样
    返回；report 缺席（None）时原样返回（幂等，重合成等调用方不受影响）。
    """
    from core.verdict_check import derive_default_failed_assertions

    if not isinstance(report, dict) or not isinstance(violations, list):
        return violations
    by_sid: dict = {}
    for sc in report.get("scenarios") or []:
        if isinstance(sc, dict):
            sid = str(sc.get("scenario_id") or sc.get("id") or "")
            if sid:
                by_sid[sid] = sc
    enriched: list = []
    for v in violations:
        if not isinstance(v, dict):
            enriched.append(v)
            continue
        sid = str(v.get("scenario_id") or "")
        sc = by_sid.get(sid)
        if sc is not None and "derived_failed_assertions" not in v:
            ars = sc.get("assertion_results")
            if not (isinstance(ars, list) and ars):
                derived = derive_default_failed_assertions(sc)
                if derived:
                    v = {**v, "derived_failed_assertions": derived}
        enriched.append(v)
    return enriched


def _write_json_atomic(path: Path, payload: object) -> None:
    """JSON 原子写单点（``_write_verdict_violations`` /
    ``_write_resynthesis_directive`` 共用，此前两处近逐字复制约 30 行）。

    薄委托 core.fs_utils.atomic_write_text 收口单点（对齐 scenario_gate.
    _atomic_write_text 先例，code-review item 055124d22edd）：mkstemp 唯一
    临时名 + fsync + os.replace + 权限修复（缺省 0644，与同目录
    test_scenarios.json 口径一致——旧手写版 mkstemp 恒 0600 经 replace 会
    静默收紧既有 0644 文件）+ 尽力而为目录 fsync。旧版专用 prefix 参数由
    fs_utils 的 ``.{目标名}.XXXX.tmp`` 唯一临时命名取代（并发可辨识性不降），
    两处调用点已同步去掉该参数。json.dumps 的 TypeError/ValueError 在委托
    前抛出、写盘失败抛 OSError，异常面与旧实现一致，仍由调用方统一 WARNING
    留痕。
    """
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _write_verdict_violations(
    pipeline, spec_name: str, violations: list, report: Optional[dict] = None
) -> None:
    """落盘裁决驳回清单（verdict-rejection-retry：judge 重试幂等陷阱修复）。

    fix-budget-counting-semantics 复盘：judge 首轮补齐 classification/evidence
    但漏 assertion_triage，重试 judge 读到已增强的 report 后判定「无需改写」
    再次跳过，校验必然复败 → blocked。将违规明细落盘，由 agent_runner 注入
    重试 prompt（见 _verdict_rejection_section），告知重试 judge 缺口所在。

    verdict-step-failure-evidence-derivation 1.2：传入 ``report`` 时对步骤失败
    型场景（assertion_results 空表 + 失败信号）的违规条目附派生缺省清单
    （``derived_failed_assertions``），重试 prompt 直接给出应申报条目；重试
    次数与 blocked 推进逻辑不变。
    """
    # 判空由 _attach_derived_failed_assertions 内部守卫单点处理（None/非 dict
    # 原样返回 violations，幂等），调用点不再重复判空。
    payload = _attach_derived_failed_assertions(report, violations)
    try:
        path = pipeline._verdict_violations_path(spec_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 原子替换（与 _write_resynthesis_directive 同口径，样板收编至
        # _write_json_atomic）：写入中途崩溃不留截断 JSON——读侧 fail-open
        # 会丢违规明细致重试 judge 盲重试；写失败由外层 WARNING 统一留痕。
        _write_json_atomic(path, payload)
    except (OSError, TypeError, ValueError) as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"裁决驳回清单写盘失败 '{spec_name}': {e}",
        )


def _clear_verdict_violations(pipeline, spec_name: str) -> None:
    try:
        pipeline._verdict_violations_path(spec_name).unlink(missing_ok=True)
    except OSError:
        pass


def _spec_dir_component(spec_name: str) -> str:
    """spec 名 → verify-progress 单一路径分量（委托 path_safety.safe_component 单源）。

    code-review 9665956bd581：本函数原为 percent-escape 方案（1c4a4c61bcc0 /
    6a6d211c0b47），与同一拒绝闭环的其余读写方不一致——judge_files
    （save_attribution / build_requeue_manifest / clear_requeue_manifest）与
    引擎写侧（_save_report / fastlane._verify_dir / report_gate.
    verify_progress_dir）走 safe_component 下划线替换，prompt_builder 三处
    读点（_verdict_rejection_section / _resynthesis_directive_section /
    _requeue_manifest_section）又用裸 spec_name 内插：病理 spec 名（含
    ``/``、``..`` 等非 kebab 形态）时同一闭环写出的 verdict_violations.json
    与 requeue_manifest.json 分落不同目录、三段定向注入全部读空。现收敛为
    safe_component 薄委托，与全框架 verify-progress 目录净化口径单源一致；
    原非法名 percent-escape 的 ``%`` 撞名防御（6a6d211c0b47）随之取消——
    safe_component 无 percent-escape 空间，「合法 ``a%2Fb`` 撞非法 ``a/b``
    转义产物」的碰撞形态在新映射下不复存在。正常 kebab-case spec 名两方案
    同为原名，既有目录映射与历史落盘读取不受影响。

    非 str（异常上游形态）不经 safe_component 的 ``str()`` 兜底（如 None 会
    派生 ``"None"`` 分量），保留固定隔离分量 ``_invalid_spec_name``。
    """
    if not isinstance(spec_name, str):
        return "_invalid_spec_name"
    return safe_component(spec_name)


def _verdict_violations_path(pipeline, spec_name: str) -> Path:
    return (
        pipeline._context.project_root
        / ".fenix"
        / "verify-progress"
        / _spec_dir_component(spec_name)
        / "verdict_violations.json"
    )


def _resynthesis_directive_path(pipeline, spec_name: str) -> Path:
    return (
        pipeline._context.project_root
        / ".fenix"
        / "verify-progress"
        / _spec_dir_component(spec_name)
        / _RESYNTHESIS_DIRECTIVE_FILENAME
    )


def _read_resynthesis_directive(pipeline, spec_name: str) -> dict:
    """读取重合成指令（缺失/损坏返回 {}，fail-open）。"""
    try:
        path = pipeline._resynthesis_directive_path(spec_name)
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, TypeError, ValueError, RecursionError):
        return {}


def _clear_resynthesis_directive(pipeline, spec_name: str) -> None:
    """合规采纳后清除重合成指令（防下轮误注入）。写失败静默。"""
    try:
        pipeline._resynthesis_directive_path(spec_name).unlink(missing_ok=True)
    except OSError:
        pass


def _resynthesis_directive_scenarios(pipeline, report: dict, violations: list) -> list:
    """提取被拒场景的差异化素材（重合成指令输入）。

    对违规组内每个 scenario_id，从 report 取：分类、状态、
    first_failed_step 原文、失败步骤序号、断言 label 清单——judge 改写
    归因文本时必须引用本场景局部数据（MUST NOT 套用共享模板串）。
    """
    from core.verdict_check import extract_step_number

    involved = set()
    for v in violations or []:
        if not isinstance(v, dict):
            continue
        for sid in v.get("scenario_ids") or []:
            if sid:
                involved.add(str(sid))
    rows = []
    for sc in report.get("scenarios") or []:
        if not isinstance(sc, dict):
            continue
        sid = str(sc.get("scenario_id") or sc.get("id") or "")
        if sid not in involved:
            continue
        evidence = sc.get("evidence") or {}
        ffs_text = ""
        if isinstance(evidence, dict):
            ffs = evidence.get("first_failed_step") or ""
            if isinstance(ffs, str):
                ffs_text = ffs
        triage = sc.get("assertion_triage") or []
        labels = []
        if isinstance(triage, list):
            for t in triage:
                if isinstance(t, dict):
                    assertion = str(t.get("assertion") or "").strip()
                    if assertion:
                        labels.append(assertion)
        rows.append(
            {
                "scenario_id": sid,
                "classification": str(sc.get("classification") or ""),
                "status": str(sc.get("status") or ""),
                "first_failed_step": ffs_text,
                "failed_step_number": extract_step_number(ffs_text),
                "assertion_labels": labels,
            }
        )
    return rows


def _write_resynthesis_directive(
    pipeline,
    spec_name: str,
    report: dict,
    violations: list,
    rejection_round: int,
    resynthesis_attempts: int,
) -> None:
    """写重合成指令文件（fix-verdict-dedup-resynthesis D1）。

    内容：被拒场景清单（scenario_ids + reason）、逐场景现有归因文本与
    框架已掌握的场景局部数据（失败步骤序号 / 断言 label）作为差异化素材、
    拒绝计数（rejection_round / resynthesis_attempts，独立轻量计数落在
    verify-progress 目录，不膨胀 STATE.md；attempts 只计已实际执行的重合成
    轮次，入口按 prior 原值落盘、派发成功后由调用方补记）。写失败降级
    （WARNING 留痕，不阻断闭环，只影响重合成 prompt 注入）。
    """
    try:
        payload = {
            "spec": spec_name,
            "rejection_round": rejection_round,
            "resynthesis_attempts": resynthesis_attempts,
            "violations": violations,
            "scenarios": pipeline._resynthesis_directive_scenarios(report, violations),
        }
        path = pipeline._resynthesis_directive_path(spec_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 原子替换样板收编至 _write_json_atomic（同 _write_verdict_violations
        # 口径）：写失败由外层 WARNING 统一留痕——零留痕时重试 judge 收不到
        # 定向修复素材，会白烧满重合成预算才升级且 .json.tmp 残留。
        _write_json_atomic(path, payload)
    except (OSError, TypeError, ValueError) as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"重合成指令写盘失败 '{spec_name}': {e}",
        )


def _parse_resynthesis_counts(
    pipeline, spec_name: str, prior: object
) -> "tuple[int, int]":
    """重合成指令计数字段兜 0 解析单源（attempts 与 rejection_round 同口径）。

    code-review cf12e79a85d5：``_handle_attr_dedup_rejection`` 与
    ``_handle_scenario_requeue`` 原各持一份近逐字拷贝（``int(... or 0)`` +
    兜 0 + warning 留痕，各自带「与对方同口径」注释互指），收敛到本助手防
    只改其一的静默漂移。兜 0 语义即 49821e0ef973 / 37ff03ef81c7 既有口径：
    directive 文件被人工编辑/外部工具写坏（非数值串）时 int() 抛
    TypeError/ValueError，外溢会沿拒绝闭环折算 cause=requeue_error——该文件
    仅在被采纳或预算耗尽升级时清除，升级又位于解析之后，损坏条目会让每一轮
    都在同一处失败、spec 反复 requeue_error 停滞到 stuck 兜底；按 0 兜底并
    warning 留痕，计数自本轮重新累计，闭环保持自愈。

    Returns:
        (resynthesis_attempts, rejection_round)；prior 非 dict（防御式，
        读侧 ``_read_resynthesis_directive`` 正常恒返回 dict）时两者均为 0。
    """
    if not isinstance(prior, dict):
        return 0, 0
    values = []
    for field in ("resynthesis_attempts", "rejection_round"):
        try:
            values.append(int(prior.get(field) or 0))
        except (TypeError, ValueError, OverflowError):
            values.append(0)
            pipeline._context.logger.warning(
                "pm_engine",
                f"重合成指令计数字段损坏已兜 0 '{spec_name}': "
                f"{field}={prior.get(field)!r}",
            )
    attempts, rejection_round = values
    return attempts, rejection_round


def _clear_verdict_injection_files(pipeline, spec_name: str) -> None:
    """终局出口三件套注入文件清除单源（directive / manifest / violations）。

    各终局出口（派发失败 / report_missing / 二次违规 / frozen·cancelled
    让位 / 重合成预算耗尽升级）须同点同口径清除 resynthesis_directive、
    requeue_manifest、verdict_violations 三份 prompt 注入文件——历史事故
    正是每个新增出口漏清其一，stale 文件被 prompt_builder 各注入段按
    「文件在场」无条件注入、锚定新 episode 首 judge，事后逐个补齐
    （e92461050ae5 / 86583b22e80a / a72a0164a729 / 2aa137fa6fcb /
    bdfac9e49a2c）；收敛本助手后，后续新增终局出口只依赖单一入口，不再
    人肉同步三行（code-review item ab709f1b18b6）。三清各自 fail-open
    （unlink missing_ok / OSError 静默，文件缺失不报错），调用顺序
    directive → manifest → violations 与既有出口逐字一致。合规采纳路径走
    _adopt_report（violations 先清），不经本助手。
    """
    pipeline._clear_resynthesis_directive(spec_name)
    pipeline._clear_requeue_manifest(spec_name)
    pipeline._clear_verdict_violations(spec_name)


def _escalate_dedup_resynthesis(
    pipeline, spec_name: str, rejection_round: int, violations: list
) -> dict:
    """重合成预算耗尽（连续 2 轮重合成仍被拒）→ blocked + admin 升级告警。

    error 携带多轮违规摘要；spec 置 blocked 后自动链路对 status 的改写被
    update_spec 剥离（人工接管），MUST NOT 无限重试重合成。

    Returns:
        {"ok", "cause", "violations", "dispatch_error", "blocked_persisted"}
        （与 ``_verify_verdict_evidence`` 同契约外加落盘事实键；
        cause 恒为 batch_attribution_dedup，blocked 落盘事实由
        blocked_persisted 键如实携带，pipeline 消费分支据实改写对账文案）。
    """
    # 与 _verdict_violations_evidence 同口径截断（20 条 + 总数注明，经
    # _truncated_violation_view 单源，[fenix-code-fix:f3722c91f574]）：违规
    # 多时 error 字段直入 STATE.md，无总长上限会膨胀数 KB——截断后单条 error
    # 有界（≤20×160 字符）。
    shown_violations, truncation_note = _truncated_violation_view(violations)
    summary = "; ".join(str(v.get("reason") or "")[:160] for v in shown_violations)
    if truncation_note:
        summary = f"{summary}; {truncation_note}"
    error = (
        f"批量归因查重连续 {rejection_round} 次拒绝采纳"
        f"（含 {_RESYNTHESIS_MAX_ATTEMPTS} 轮轻量重合成仍同文），"
        f"已 blocked 等待人工裁决（违规摘要: {summary}）"
    )
    # 升级即清除重合成指令（计数已随 error/告警留痕）：人工按
    # recommended_action 修正归因解除 blocked 后，若新一轮 judge 全新产物
    # 再次被查重拒绝（与本轮无关的新原因），必须从 0 重新走满
    # _RESYNTHESIS_MAX_ATTEMPTS 轮轻量重合成预算——残留 attempts 会让
    # 首轮拒绝即再升级，重合成自愈通道对此 spec 永久失效（预算跨人工
    # 接管周期「永久累计」而非「连续 2 轮」）；同时避免 stale 指令被
    # judge prompt 注入段误读。合规采纳路径的清除语义不变。
    # code-review 2aa137fa6fcb：同点同 fail-open 口径清回炉清单——否则
    # blocked 解除后新一轮 judge 派发经 prompt_builder._requeue_manifest_section
    # 仍被上一 episode 的「只重做 requeue 子集、其余场景 MUST NOT 重写」约束
    # （该段逐轮无条件注入），与 directive 侧 stale 隐患同型同治；
    # _adopt_report 采纳路径本就两者同清。
    # code-review bdfac9e49a2c：同点同 fail-open 口径清裁决驳回清单——否则
    # blocked 解除后的全新 judge 派发经 prompt_builder._verdict_rejection_section
    # 仍按「文件在场」注入上一 episode 的「强制修复 / 轻量重合成禁止复现与改判定」
    # 旧纪律（该段无新鲜度判据），把新轮 judge 锁死在对旧被拒清单的轻量改写上；
    # 计数已随 error/告警留痕，清清单不丢事实，新轮再被拒时
    # _handle_attr_dedup_rejection 会重新写盘本轮清单，注入闭环不受影响。
    # 三清收敛 _clear_verdict_injection_files 单源（item ab709f1b18b6），
    # 顺序 directive → manifest → violations 与原出口逐字一致。
    _clear_verdict_injection_files(pipeline, spec_name)
    # blocked 落盘容错（code-review item 1d1f9483ad48，与下方 notifier 及
    # escalation.py 裁决路径写点的「写盘失败不得抛穿」包裹模式对齐）：
    # update_spec 含磁盘 IO 且不吞 OSError，磁盘满/权限异常若裸外溢会沿
    # _handle_attr_dedup_rejection → _rejection_closure 的 except 折算为
    # cause=requeue_error——admin 无升级记录、spec 停留 testing 停滞到 stuck
    # 兜底，且三件套已被上方清除（预算证据丢失）。失败仅 ERROR 留痕，
    # 照常走 notifier 与结构化返回，不抛穿收口链。
    # 返回值必须消费（code-review item 2e3f2e240d2d）：条目缺失/被并发删除时
    # update_spec 返回 False 而不抛异常——原实现只包 try/except 未接返回值，
    # 仍向 notifier 宣称「已 blocked」，且 cause=batch_attribution_dedup 的
    # 消费侧语义是「blocked + 升级均已落盘」，会误导调用方认为 SPEC 已
    # blocked。现按落盘事实分叉（比照 judge_gate._judge_hard_cap_freeze 的
    # freeze_persisted 范式），notifier 文案与 evidence 明确未落盘形态。
    # code-review item b66b884fa71f：结构化返回值同步携带 blocked_persisted
    # 键——cause 字符串保持 batch_attribution_dedup 不变（不破坏既有匹配），
    # pipeline 消费分支据该键改写对账文案（未落盘时不再宣称「已 blocked」，
    # 与 _rejection_closure docstring 的消费侧语义前提判据一致）。
    blocked_persisted = False
    # applied_out 核对（code-review item f8640e33a2ef，与 legacy
    # ad803fa72d56 / task_reflow b7a0f425b6bb 同款消费）：update_spec 返回
    # True 只代表条目存在且部分字段生效——本写与冻结落盘之间存在窗口，条目
    # 恰被并发冻结时 _apply_updates_entry 剥离 status 写（error 照常落盘）
    # 而 update_spec 照常返回 True，此刻「已 blocked」宣称与落盘事实解耦
    # （spec 仍停留 testing/冻结态）。blocked_persisted 改判「返回 True 且
    # _stripped 不在场」，未生效时按落盘事实分叉留痕并改写 notifier 文案
    # （下方 blocked_state）。
    _applied: dict = {}
    try:
        _update_ok = pipeline._context.state_machine.update_spec(
            spec_name,
            {
                "status": "blocked",
                "error": error,
            },
            applied_out=_applied,
        )
        blocked_persisted = bool(_update_ok) and "_stripped" not in _applied
        if not blocked_persisted:
            if _update_ok:
                pipeline._context.logger.error(
                    "pm_engine",
                    f"重合成预算耗尽 blocked 未生效 '{spec_name}'（update_spec "
                    f"返回 True 但 status='blocked' 写被并发冻结剥离，error 已随"
                    f"更新落盘、spec 状态未变更，升级告警照发可人工介入）",
                )
            else:
                pipeline._context.logger.error(
                    "pm_engine",
                    f"重合成预算耗尽 blocked 未落盘 '{spec_name}'（SPEC 条目缺失/"
                    f"被并发删除，spec 状态未变更、升级告警照发可人工介入）",
                )
    except Exception as e:
        pipeline._context.logger.error(
            "pm_engine",
            f"重合成预算耗尽 blocked 落盘失败 '{spec_name}'（spec 状态未变更、"
            f"升级告警照发可人工介入）: {type(e).__name__}: {e}",
        )
    blocked_state = (
        "已 blocked"
        if blocked_persisted
        else "blocked 未落盘（条目缺失/冻结剥离/写盘失败）"
    )
    # 升级通道自身失败不得抛穿裁决流程（与 escalation.py 升级路径的包裹
    # 模式对齐）：blocked 处置已在上方 update_spec 落盘，notifier 抛异常仅记
    # warning（人工唤起仍有 blocked_stuck 兜底）；裸外溢会沿
    # _handle_attr_dedup_rejection → _rejection_closure 的 except 折算为
    # cause=requeue_error，admin store 无任何升级记录（区别于本函数正常
    # 返回的 cause=batch_attribution_dedup——彼时升级已照发、blocked 落盘
    # 事实以返回 dict 的 blocked_persisted 键如实随行）。
    try:
        pipeline._context.escalation_notifier(
            spec_name=spec_name,
            signal_type="verdict_dedup_resynthesis_exhausted",
            severity="critical",
            description=(
                f"'{spec_name}' 批量归因查重连续拒绝（含 {_RESYNTHESIS_MAX_ATTEMPTS} "
                f"轮轻量重合成）{blocked_state}，等待人工裁决"
            ),
            evidence=(
                f"spec={spec_name}; rejections={rejection_round}; "
                f"blocked_persisted={blocked_persisted}; 违规摘要: {summary}"
            ),
            recommended_action=("人工核查归因模板偷懒或级联豁免误判；修正归因后解除 blocked"),
        )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"重合成预算耗尽升级告警失败 '{spec_name}'（非阻塞，"
            f"blocked 处置{'已落盘' if blocked_persisted else '未落盘'}、"
            f"仅告警通道失败）: {type(e).__name__}: {e}",
        )
    return {
        "ok": False,
        "cause": "batch_attribution_dedup",
        "violations": violations,
        "dispatch_error": "",
        # blocked 落盘事实随行（item b66b884fa71f）：消费分支据此改写对账
        # 文案，未落盘形态不再宣称「已 blocked」（spec 仍 testing）。
        "blocked_persisted": blocked_persisted,
    }


def _handle_attr_dedup_rejection(
    pipeline, spec_name: str, report: dict, dedup_violations: list
) -> dict:
    """批量归因查重拒绝统一收口（首轮 + 重试轮共用）。

    ``_verify_verdict_evidence`` 的查重拒绝处（首轮 + 重试轮）全部经此闭环：
      1. 落盘违规清单（``_write_verdict_violations``，重试 prompt 经
         ``_verdict_rejection_section`` 注入定向修复纪律）+ 写
         ``dedup_resynthesis_directive.json``（重合成指令：被拒场景清单 +
         逐场景现有归因 + 步骤序号/断言 label 差异化素材）；
      2. 派发轻量重合成 judge run（``run_planner(spec_name, "judge")``——
         复用既有 judge 重试通道，frozen 门/取消旗标/stale-result 防护/产物
         硬门全部免费继承），只重写被拒场景的归因文本字段，不重做调查/复现；
      3. 重合成产物回灌完整校验链（load_report → validate_report → 归因
         分级门 → 查重门，与既有路径同源、非旁路），合规按既有语义采纳
         （清 violations + 清 directive + 状态映射重写 + 裁决缓存）；
      4. 重合成产物仍被查重拒绝 → 连续拒绝计数递增（directive 文件
         resynthesis_attempts 字段，派发成功后补记——派发失败轮不占预算），
         达预算上限（2 轮）→ blocked + admin 升级告警，MUST NOT 无限重试。

    Returns:
        {"ok", "cause", "violations", "dispatch_error"}（与
        ``_verify_verdict_evidence`` 同契约；cause=pass 时重合成已闭环
        采纳，其余 cause 由调用方按既有语义处置）。升级出口
        （``_escalate_dedup_resynthesis``）另附 blocked_persisted 键随行
        透传（item b66b884fa71f，消费分支据实改写对账文案）。
    """
    from core.verdict_check import (
        validate_report,
        enforce_status_mapping,
        load_report,
        save_report,
    )

    # 1) 违规清单落盘（verdict_violations.json 通道，与既有校验违规同源）；
    #    条目键集构造与元素形态过滤收编 _normalized_violation_entries 单点
    #    （防两份拷贝漂移，详证见助手 docstring）：非 dict 跳过，不以 v.get
    #    裸外溢 AttributeError（本函数位于拒绝收口链上，异常会沿
    #    _rejection_closure 的 try 折算为 cause=requeue_error，spec 反复停滞
    #    到 stuck 兜底）。
    violations_entries = _normalized_violation_entries(dedup_violations)
    pipeline._write_verdict_violations(spec_name, violations_entries)

    # 预算计数「读 prior → 判预算 → 写 attempts」原子化（code-review item
    # 7b741bb17ffb）：同 spec 双活跃 run（manual-intervention 与
    # blocked_stuck 各一）可能几乎同时采纳裁决（见
    # verify_report.record_verdict_round docstring）。无锁的读改写会让两个并发
    # 拒绝各自读旧 attempts、各自派发一轮重合成再各自写回（后写覆盖先写），
    # 实际派发次数突破 _RESYNTHESIS_MAX_ATTEMPTS 且升级时点被推后，每次多派
    # 发的都是额外 judge run 成本。
    # 以 directive 同目录伴生 ``.<name>.lock``（fs_utils.with_file_lock 标准
    # 布局）串行化该临界区：锁内只做计数读改写（_read/_write_resynthesis_
    # directive 自身不再取锁，无重入死锁面）；违规清单落盘、run_planner 派发
    # 与升级处置（update_spec/notifier）等 IO 全部留在锁外，避免持锁跨调
    # 用——MUST NOT 在持有该锁时再次进入本函数。
    prior_attempts = 0
    rejection_round = 0

    def _consume_resynthesis_budget() -> bool:
        nonlocal prior_attempts, rejection_round
        # 计数字段兜 0 解析收敛单源（code-review item cf12e79a85d5；兜 0 语义
        # 即 49821e0ef973 原口径，详证见助手 docstring）。
        prior = pipeline._read_resynthesis_directive(spec_name)
        prior_attempts, rejection_round = _parse_resynthesis_counts(
            pipeline, spec_name, prior
        )
        rejection_round += 1
        # 预算上限（design D2：连续 2 次重合成仍被拒 → 升级人工，MUST NOT 无限重试）
        if prior_attempts >= _RESYNTHESIS_MAX_ATTEMPTS:
            return True
        # 2) 重合成指令落盘（含差异化素材与拒绝计数）。attempts 保持 prior 原
        #    值不预扣（code-review 01cc08411262）：预算计数只反映「已实际执行
        #    的重合成轮次」——本轮尚未派发，若按 prior+1 预扣而派发以
        #    dispatch_failed 告终（该分支刻意保留 directive 延续预算），零产物
        #    轮也占用预算，连续两轮派发失败即令第三轮拒绝在零执行形态下升级
        #    blocked，违背 D2「连续 2 轮轻量重合成仍同文才升级」的预算语义。
        #    补记由派发成功后的 _mark_resynthesis_executed 锁内完成。
        pipeline._write_resynthesis_directive(
            spec_name,
            report,
            violations_entries,
            rejection_round=rejection_round,
            resynthesis_attempts=prior_attempts,
        )
        return False

    budget_exhausted = with_file_lock(
        pipeline._resynthesis_directive_path(spec_name),
        _consume_resynthesis_budget,
    )

    if budget_exhausted:
        pipeline._context.logger.error(
            "pm_engine",
            f"批量归因查重拒绝采纳（重合成预算耗尽）'{spec_name}'（第 "
            f"{rejection_round} 次）— 升级 blocked 等待人工裁决",
        )
        return pipeline._escalate_dedup_resynthesis(spec_name, rejection_round, violations_entries)

    pipeline._context.logger.warning(
        "pm_engine",
        f"批量归因查重拒绝采纳 '{spec_name}'（第 {rejection_round} 次，"
        f"已重合成 {prior_attempts} 轮）— 派发轻量重合成 judge run"
        f"（只重写被拒场景归因字段，禁止复现/调查/改判定）",
    )

    # 3) 派发重合成 judge（复用 judge 通道；异常立即早退，禁止复读旧 report）
    # 轮内记账（code-review item 15dff451de8b，judge_gate.py 调用点规则）：此
    # 路径直接 run_planner 不经 gate，与 verdict-retry 路径同口径记账——查重
    # 反复拒绝时轮内/全局重裁决计数必须增长，否则绕过轮内 2 次与
    # judge_rerun_count 上限治理（仅剩 _RESYNTHESIS_MAX_ATTEMPTS 独立兜底）。
    pipeline._judge_charge_verdict_retry(spec_name, violations_entries)
    # ── 派发壳三分支（异常 / None 契约违约 / 派发失败）单源 _dispatch_judge，
    # 与 verdict-retry 轮同构收敛；成功 → AgentRunResult 继续下方校验链，
    # 任一失败 → 失败 result dict 原样早退（禁止 load_report 复读旧产物）。
    re_judge = _dispatch_judge(pipeline, spec_name, violations_entries, "重合成")
    if isinstance(re_judge, dict):
        # code-review 886921f0aca0：dispatch_frozen/cancelled 属人工接管让位
        # ——与上方 report_missing/二次违规出口及 _escalate_dedup_resynthesis
        # 清除点同口径清三件套（e92461050ae5）：滞留的 directive 会使解除接
        # 管后的新 episode 首 judge 仍被旧纪律锚定（prompt_builder 按「文件
        # 在场」无条件注入），attempts 亦跨接管周期残留累计。dispatch_failed
        # 非人工接管（引擎将重派同一 spec），保留 directive 以延续重合成预算
        # 与差异化素材（attempts 已不预扣，失败轮零占用——派发成功后下方补记，
        # item 01cc08411262）——两分支差异依据见此。
        if re_judge.get("cause") in ("dispatch_frozen", "dispatch_cancelled"):
            _clear_verdict_injection_files(pipeline, spec_name)
        return re_judge

    # 3.5) 派发成功 → 本轮重合成已实际执行，此刻才补记预算计数（code-review
    #      item 01cc08411262）：锁内重读重写与入口临界区同一 7b741bb17ffb
    #      串行化口径，attempts 恒等于已实际执行的重合成轮次——dispatch_failed
    #      轮不动计数（directive 保留延续预算但零占用），升级与上方日志文案
    #      取值随之与事实一致。
    def _mark_resynthesis_executed() -> None:
        # directive 已被并发出口清除（frozen/cancelled 让位、采纳清理、升级
        # 三清）时不复活：补记 fail-open，文件不在场即预算上下文已终结，
        # 下一 episode 从零计。
        prior = pipeline._read_resynthesis_directive(spec_name)
        if not isinstance(prior, dict) or not prior:
            return
        executed, observed_round = _parse_resynthesis_counts(pipeline, spec_name, prior)
        pipeline._write_resynthesis_directive(
            spec_name,
            report,
            violations_entries,
            rejection_round=observed_round,
            resynthesis_attempts=executed + 1,
        )

    with_file_lock(
        pipeline._resynthesis_directive_path(spec_name),
        _mark_resynthesis_executed,
    )

    # 4) 重合成产物回灌完整校验链（与 _verify_verdict_evidence 既有路径同源）
    report2 = load_report(pipeline._context.project_root, spec_name)
    if report2 is None:
        # code-review e92461050ae5：终局早退前与 _escalate_dedup_resynthesis
        # 清除点同口径清三件套注入文件——本轮落盘的 verdict_violations /
        # directive /（场景级路径的）requeue_manifest 若滞留，blocked 解除后
        # 新 episode 首 judge 经 prompt_builder 各注入段仍按「文件在场」无条件
        # 注入上一 episode 旧纪律，resynthesis_attempts 亦跨接管周期永久累计、
        # 截断新 episode 本应从零计的自愈预算；明细已随本返回 dict 交调用方
        # blocked 留痕，清文件不丢事实（清点均 fail-open，文件缺失不报错）。
        _clear_verdict_injection_files(pipeline, spec_name)
        return {
            "ok": False,
            "cause": "report_missing",
            "violations": violations_entries,
            "dispatch_error": "",
        }
    result2 = validate_report(report2)
    if not result2["ok"]:
        # 重合成产物在分类/证据层仍不合规（非查重）→ 既有「二次违规」处置
        pipeline._context.logger.error(
            "pm_engine",
            f"重合成产物证据分类仍不合规 '{spec_name}'："
            f"{[str(v.get('scenario_id') or v.get('id') or '?') for v in _iter_violation_dicts(result2['violations'])]}",
        )
        # code-review e92461050ae5：二次违规终局返回前同口径清三件套（与上方
        # report_missing 出口及 _escalate_dedup_resynthesis 清除点对齐）——
        # blocked 交人工后，下一 episode 首 judge 不得被上一 episode 的
        # violations/directive/manifest 旧纪律锚定（prompt_builder 各注入段
        # 均按「文件在场」无条件注入、无新鲜度判据），attempts 亦不得跨接管
        # 周期永久累计；明细已随本返回 dict 留痕，清文件不丢事实。
        _clear_verdict_injection_files(pipeline, spec_name)
        return {
            "ok": False,
            "cause": "violations",
            "violations": result2["violations"],
            "dispatch_error": "",
        }
    # 归因分级门 + 查重门（同一入口位，非旁路；dedup2 is None → 既有
    # 「跳过分级照常采纳」语义，拒绝收口在下方）。
    dedup2 = _run_attribution_gate(pipeline, spec_name, report2, "（重合成）")

    # ── 批量归因查重拒绝门（在分级 try 之外，code-review ab428d7a4e07）──
    # 拒绝处置路径自身异常 MUST NOT 被上方 except 吞掉后落入下方清
    # violations/directive + cause=pass 采纳收口（重合成仍被查重拒绝的
    # 产物被静默采纳）；也不得裸外溢（engine 层会降级旧版 verifier 旁路
    # 查重门）——单独 try 折算为 cause=requeue_error 失败返回（独立 cause，
    # 不复用 batch_attribution_dedup，见 _rejection_closure docstring）
    # （宁可不推进不采纳）。
    # [fenix-code-fix:e19babb62b7d] 同首轮口径：.get 防御取 ok，缺键
    # 走「跳过分级照常采纳」，不裸取炸穿。
    if dedup2 is not None and dedup2.get("ok") is False:
        # 重合成产物再拒 → 递归进入下一轮场景级回炉（或达上限升级）
        return _rejection_closure(pipeline, spec_name, report2, dedup2, "（重合成轮）")

    # 5) 合规采纳：清 violations + 清 directive + 清回炉清单 + 状态映射
    #    重写 + 裁决缓存
    adopted = _adopt_report(pipeline, spec_name, report2, "重合成采纳")
    # 重合成 run 归因带出（code-review item fb10b5441102，对齐重试轮
    # d1ca2a793956 口径）：被采纳的裁决产物实由本轮重合成 judge（re_judge）
    # 产出——不带出该键，主路径 verdict_judge_run 会错位到白跑的最初 run
    # （tester_run/trigger_run_id 随之失真）。嵌套递归经 _rejection_closure /
    # _handle_scenario_requeue 原样上抛该键，最内层（实际产出报告的）重合成
    # run 归因正确。
    if isinstance(adopted, dict):
        adopted["dispatch_run_id"] = getattr(re_judge, "run_id", None)
    pipeline._context.logger.warning(
        "pm_engine",
        f"重合成产物合规 '{spec_name}' — 已按既有语义采纳推进",
    )
    return adopted


def _handle_scenario_requeue(pipeline, spec_name: str, report: dict, dedup: dict) -> dict:
    """场景级归因查重拒绝统一收口（add-judge-incremental-attribution 2.2 / D2-D3）。

    ``_verify_verdict_evidence`` 的查重拒绝处（首轮 + 重试轮 + 重合成轮）全部
    经此闭环。与 ``_handle_attr_dedup_rejection``（整批重合成）同构，但判定
    粒度降为场景（D2）：命中重复的归因置 ``requeue``，非重复置 ``accept``
    保留——MUST NOT 因子集重复废弃整轮已写盘归因。

    流程：
      1. 逐场景条目落盘（judge_attribution.json：id/attribution/status
         accept|requeue/timestamp）+ 回炉清单（requeue_manifest.json：
         requeue 子集清单）——已 accept 场景归因保留复用（design D2）；
      2. 回炉子集 = 全量（100% 重复，模板化硬编码）→ 记录全量回炉语境，
         escalation 告警沿既有预算路径照发（design D3：查重防御不弱化）；
      3. 部分重复 → 静默回炉子集：委托 ``_handle_attr_dedup_rejection``
         落盘违规清单 + 重合成指令（只含 requeue 子集差异化素材）→ 派发
         轻量重合成 judge run（只重做 requeue 子集）→ 回灌完整校验链；
         仍重复 → 预算内递归，达上限 blocked + admin 升级（MUST NOT 无限重试）。

    Returns:
        {"ok", "cause", "violations", "dispatch_error"}（与
        ``_verify_verdict_evidence`` 同契约）。
    """
    from core.verify_engine.judge_files import (
        save_attribution,
        build_requeue_manifest,
        ATTRIBUTION_STATUS_ACCEPT,
        ATTRIBUTION_STATUS_REQUEUE,
        ATTRIBUTION_MEASUREMENT_REFS_FIELD,
        ATTRIBUTION_CONTROL_SAMPLES_FIELD,
        attribution_refs,
        judge_env_evidence_gate,
    )
    from core.verdict_check import scenario_attribution_summary, ENGINE_CASCADE_EXEMPT_KEY

    requeue_ids = [str(s) for s in (dedup.get("requeue_ids") or [])]
    accept_ids = [str(s) for s in (dedup.get("accept_ids") or [])]
    # [fenix-code-fix:6edb0268cf53] counts 形态归一（与 _run_attribution_gate
    # 对 dedup 本体的「非 dict 非 None 归一」先例同口径）：查重结果契约违约把
    # counts 写坏为 list/str 等非 dict 真值时归一为 {} 并 warning 留痕——否则
    # 下方 counts.get(...) 抛 AttributeError，不在 except (TypeError,
    # ValueError) 捕获面内，会沿 _rejection_closure 的 try 折算为
    # cause=requeue_error（spec 反复停滞到 stuck 兜底），违反本函数自述的
    # 「损坏计数不判全量回炉」兜 0 语义（与 directive 计数走
    # _parse_resynthesis_counts 兜 0 的同源口径一致）。
    counts = dedup.get("counts") or {}
    if not isinstance(counts, dict):
        pipeline._context.logger.warning(
            "pm_engine",
            f"批量归因查重计数字段形态异常 '{spec_name}'"
            f"（counts 非 dict，按空计数兜 0、不判全量回炉）: "
            f"{type(counts).__name__}",
        )
        counts = {}
    # 条目键集构造与元素形态过滤收编 _normalized_violation_entries 单点
    # （防两份拷贝漂移，详证见助手 docstring）：非 dict 跳过，不以 v.get
    # 裸外溢 AttributeError（本函数位于拒绝收口链上，异常会沿
    # _rejection_closure 的 try 折算为 cause=requeue_error，spec 反复停滞
    # 到 stuck 兜底）。
    violations_entries = _normalized_violation_entries(dedup.get("violations"))

    # 1) 逐场景条目落盘：从 report 非 PASS 场景提取归因摘要，按查重结果
    #    置 accept/requeue（写失败静默降级——judge_attribution.json 是
    #    审计/回炉状态文件，不阻断既有重合成闭环）。
    #    env 归因证据门（evo-env-attribution-evidence-gate 1.2 主门）：将
    #    被置 accept 的 env 归因条目先过证据门——量测+窗外对照双要件缺失时
    #    不落 accept，按既有 requeue 状态降级并注明缺失项（gate_missing/
    #    gate_note）；证据引用字段（measurement_refs/control_samples）随
    #    条目落盘（1.3：字段填充在条目构造侧完成）。级联豁免场景（引擎
    #    合成条目）不参与证据门，豁免语义下 MUST NOT 被回炉改写。
    try:
        entries = []
        env_gate_degraded_ids = []
        requeue_set = set(requeue_ids)
        for sc in report.get("scenarios") or []:
            if not isinstance(sc, dict):
                continue
            if sc.get("status") in ("pass", "passed"):
                continue
            sid = str(sc.get("scenario_id") or sc.get("id") or "")
            if not sid:
                continue
            entry = {
                "id": sid,
                "attribution": scenario_attribution_summary(sc),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            measurement_refs = attribution_refs(sc, ATTRIBUTION_MEASUREMENT_REFS_FIELD)
            control_samples = attribution_refs(sc, ATTRIBUTION_CONTROL_SAMPLES_FIELD)
            if measurement_refs:
                entry["measurement_refs"] = measurement_refs
            if control_samples:
                entry["control_samples"] = control_samples
            gate_ok = True
            gate_missing: list = []
            is_env = (
                str(sc.get("classification") or "") == "env"
                and sc.get(ENGINE_CASCADE_EXEMPT_KEY) is not True
            )
            if is_env:
                gate_ok, gate_missing = judge_env_evidence_gate(sc)
            if not gate_ok:
                # 证据门不过：不落 accept，按既有 requeue 状态降级并注明
                # 缺失项（回炉清单会收录本条目，judge 补充证据后重新归因）。
                entry["status"] = ATTRIBUTION_STATUS_REQUEUE
                entry["gate_missing"] = list(gate_missing)
                entry["gate_note"] = (
                    "env 证据门降级：缺"
                    + _env_gate_missing_labels(gate_missing)
                    + "——回炉补充后重新归因"
                )
                env_gate_degraded_ids.append(sid)
            else:
                entry["status"] = (
                    ATTRIBUTION_STATUS_REQUEUE
                    if sid in requeue_set
                    else ATTRIBUTION_STATUS_ACCEPT
                )
            entries.append(entry)
        if entries:
            save_attribution(pipeline._context.project_root, spec_name, entries)
            if env_gate_degraded_ids:
                pipeline._context.logger.warning(
                    "pm_engine",
                    f"env 归因证据门条目降级 '{spec_name}'：场景 "
                    f"{', '.join(env_gate_degraded_ids)} 按 requeue 落盘"
                    f"（不落 accept，已注明缺失项）",
                )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"judge_attribution.json 逐场景条目落盘失败 '{spec_name}'"
            f"（不阻断回炉闭环）: {type(e).__name__}: {e}",
        )

    # 2) 回炉清单落盘（requeue 子集驱动下轮 judge 只重做该子集）
    # directive 读取并入 with_file_lock 临界区（code-review item
    # 3aa55ae61243，对齐 7b741bb17ffb 并发口径）：同 spec 双活跃 run 可能
    # 几乎同时采纳裁决（见 verify_report.record_verdict_round docstring），
    # 无锁读会在对方写前读到旧轮次号，回炉清单/日志轮次编号错位。锁内只做
    # 计数读取——本回炉闭环只消费 rejection_round 作观测编号，预算「读
    # prior → 判预算 → 写 attempts」读改写仍由委托方
    # _handle_attr_dedup_rejection 锁内重读重判，不受本读取影响；回炉清单
    # 落盘等 IO 留在锁外。与委托方锁序：本临界区先取先放，委托方随后再取
    # 同一锁，非嵌套，无重入死锁面。
    def _read_observed_rejection_round() -> int:
        # 计数字段兜 0 解析与 _handle_attr_dedup_rejection 同源（code-review
        # item cf12e79a85d5 收敛单源防漂移，兜 0 语义即 37ff03ef81c7 原口径）
        prior = pipeline._read_resynthesis_directive(spec_name)
        _, observed_round = _parse_resynthesis_counts(pipeline, spec_name, prior)
        return observed_round

    rejection_round = with_file_lock(
        pipeline._resynthesis_directive_path(spec_name),
        _read_observed_rejection_round,
    )
    try:
        build_requeue_manifest(
            pipeline._context.project_root,
            spec_name,
            rejection_round=rejection_round + 1,
        )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"回炉清单落盘失败 '{spec_name}'（不阻断回炉闭环）: " f"{type(e).__name__}: {e}",
        )

    # 3) 全量重复（回炉子集 = 全量，模板化硬编码）→ 记录全量回炉语境，
    #    escalation 沿既有预算路径照发（design D3，防御语义不弱化；与
    #    整批拒绝 escalation 同源，预算耗尽时触发 _escalate_dedup_resynthesis）。
    # 显式布尔（code-review dea990c4ffb7）：and 链真值赋值在 total/requeue
    # 缺失或为 0 时会把 None/0 赋给 is_full 而非 False；计数被写坏为非数值
    # 串时 int() 抛错，同上 rejection_round 先例按 0 兜底（损坏计数不判
    # 全量回炉）。
    try:
        total = int(counts.get("total") or 0)
        requeue = int(counts.get("requeue") or 0)
    except (TypeError, ValueError, OverflowError):
        total = 0
        requeue = 0
    # env 证据门并入的回炉 id（evo-env-attribution-evidence-gate 2.1）与
    # 查重重复驱动的回炉 id 分账：全量重复判定（模板化硬编码语义）只看
    # 查重驱动子集——证据门降级占满回炉子集时是「缺证据待补」而非「模板
    # 套用」，误标会失真并误导 escalation 文案；无证据门并入时两式等价
    # （既有语义零变化）。env_gate_requeue_ids 是净增口径（只含先前不在
    # 查重 requeue_ids 中的降级 id，交集场景留在查重侧计账，见
    # _merge_env_evidence_gate_rejections 内 [fenix-code-fix:a7be0633e789]
    # 注记），否则交集整体归证据门侧会让 is_full 在「查重 100% 重复且全缺
    # 证」时恒 False、D3 全量重复 error 日志永不命中。回炉子集仍整体受
    # 重合成预算上限约束（达上限 blocked + admin 升级，MUST NOT 无限重试）。
    env_gate_ids = {str(s) for s in (dedup.get("env_gate_requeue_ids") or [])}
    dedup_only_requeue = [s for s in requeue_ids if s not in env_gate_ids]
    gate_only_requeue = [s for s in requeue_ids if s in env_gate_ids]
    non_gate_total = total - len(gate_only_requeue)
    is_full = non_gate_total > 0 and (requeue - len(gate_only_requeue)) >= non_gate_total
    gate_only_full = bool(gate_only_requeue) and not dedup_only_requeue and non_gate_total <= 0
    if gate_only_full:
        pipeline._context.logger.warning(
            "pm_engine",
            f"env 归因证据门拒绝采纳 '{spec_name}'（第 {rejection_round + 1} 次，"
            f"回炉子集=证据门降级 {len(gate_only_requeue)} 项，缺量测/窗外对照）— "
            f"降级条目按 requeue 落盘接入既有回炉重检闭环（不触发豁免握手、"
            f"不以 env-accept 语义收尾），派发轻量重合成补充证据",
        )
    elif is_full:
        pipeline._context.logger.error(
            "pm_engine",
            f"批量归因查重拒绝采纳 '{spec_name}'（第 {rejection_round + 1} 次，"
            f"回炉子集=全量 {counts.get('requeue')}/{counts.get('total')} "
            f"100% 重复，模板化硬编码形态）— escalation 沿既有预算路径照发，"
            f"不静默回炉",
        )
    else:
        gate_suffix = (
            f"（含 env 证据门降级 {len(gate_only_requeue)} 项）"
            if gate_only_requeue
            else ""
        )
        pipeline._context.logger.warning(
            "pm_engine",
            f"批量归因查重拒绝采纳 '{spec_name}'（第 {rejection_round + 1} 次，"
            f"回炉子集 {counts.get('requeue')}/{counts.get('total')}）{gate_suffix} — "
            f"已 accept 场景归因保留复用，派发轻量重合成只重做 requeue 子集",
        )

    # 4) 委托既有重合成闭环（违规清单 + directive + 重合成 judge + 回灌
    #    校验 + 预算升级全部免费继承；重合成轮再拒经场景级递归回此方法）
    return pipeline._handle_attr_dedup_rejection(spec_name, report, violations_entries)


def _clear_requeue_manifest(pipeline, spec_name: str) -> None:
    """合规采纳后清除回炉清单（add-judge-incremental-attribution 2.2）。

    场景级回炉闭环完成（整轮查重校验通过）后清理，防下轮误注入；写失败
    静默（manifest 缺失只导致下轮零注入，不影响裁决正确性）。
    """
    try:
        from core.verify_engine.judge_files import clear_requeue_manifest

        clear_requeue_manifest(pipeline._context.project_root, spec_name)
    except OSError:
        pass


def _record_verdict_adoption(pipeline, spec_name: str, status: str, report=None) -> None:
    """裁决采纳后落盘 verdict 稳定性轮次 + STATE.md 增量时间线记账（R1/R3）。

    report 为 None 时按空失败集记录；成功时同步 STATE.md 的
    judge_rerun_count 镜像与本次验证链 token 增量（token 源复用
    verify_report._sum_verify_chain_tokens / tokens.json）。
    """
    from core.verify_report import (
        record_verdict_round,
        verdict_failed_ids,
        sum_verify_chain_tokens,
        load_run_result,
    )

    # fast-track 形态（report.json 顶层 scenarios 为空/陈旧、实际明细只在
    # run-result 侧）须同步传 run_result，让 verdict_failed_ids 经
    # _resolve_scenarios 回退解析——否则 failed_ids 恒为空或取自陈旧明细，
    # 两轮同型（同 status + 同空 failed_ids）时 is_verdict_stable 误判稳定
    # 复用裁决、跳过 judge 重派（code-review a0916f37b205）
    failed_ids = []
    if isinstance(report, dict):
        run_result = load_run_result(pipeline._context.project_root, spec_name)
        failed_ids = verdict_failed_ids(report, run_result)
    record_verdict_round(pipeline._context.project_root, spec_name, status, failed_ids)
    # STATE.md 增量时间线：本次 token 增量（累计 - 上次基线）
    # 入口 STATE 读取对齐同包 _safe_read_entry 范式（code-review item
    # f5fa867ff2ea）：read_one 裸调的瞬态 IO/权限异常会沿采纳尾段上抛，令
    # transition 已生效后的 _clear_fail_history/on_spec_verified 等收尾被
    # 跳过并被引擎外层守卫放大为整轮处置异常。读失败按空条目降级（baseline
    # 记账按全额、清零写点照常尝试）并 WARNING 留痕。
    try:
        entry = pipeline._context.state_machine.read_one(spec_name) or {}
    except Exception as e:  # noqa: BLE001 — STATE 读失败按空条目降级，不中断采纳收尾链
        pipeline._context.logger.warning(
            "pm_engine",
            f"'{spec_name}' 裁决采纳入口 STATE 读取失败（按空条目降级，baseline "
            f"按全额记账、清零写点照常尝试）: {type(e).__name__}: {e}",
        )
        entry = {}
    prev_raw = entry.get("_judge_token_baseline")
    try:
        prev = json.loads(prev_raw) if prev_raw else None
    except (TypeError, ValueError, RecursionError):
        # fix-deferred-findings 健壮性：坏 baseline 不再静默 fallback——
        # 保留 fallback 行为（prev=None，差量按当前累计全额记账），补告警。
        pipeline._context.logger.warning(
            "pm_engine",
            f"'{spec_name}' _judge_token_baseline 非合法 JSON（{prev_raw!r}），"
            "回退按当前累计全额记账",
        )
        prev = None
    if prev is not None and not isinstance(prev, dict):
        # 合法 JSON 但形状非 dict（人工写坏为 '[]'/'5'/引号串）时同型威胁：
        # (prev or {}).get 抛 AttributeError 中断采纳收尾（_clear_fail_history、
        # on_spec_verified 被跳过）——比照 directive 计数字段损坏的兜底口径
        # warning 留痕并 prev=None 走回退。
        pipeline._context.logger.warning(
            "pm_engine",
            f"'{spec_name}' _judge_token_baseline 形状非对象（{prev_raw!r}），"
            "回退按当前累计全额记账",
        )
        prev = None
    cur = sum_verify_chain_tokens(pipeline._context.project_root, spec_name)
    if cur:
        try:
            prev_input = int((prev or {}).get("input", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            prev_input = 0
        try:
            prev_output = int((prev or {}).get("output", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            prev_output = 0
        delta = {
            "input": max(0, cur["input"] - prev_input),
            "output": max(0, cur["output"] - prev_output),
        }
        # 记账写点容错（code-review item 2b78c587195e，与 judge_gate
        # _judge_round_bump「写失败不阻断主流程」同款防护）：update_spec 含
        # 磁盘 IO 且不吞 OSError，磁盘满/权限异常若上抛会中断采纳收尾链
        # （_clear_fail_history、on_spec_verified 被跳过）——失败仅 WARNING
        # 留痕，增量缺失只影响 STATE 时间线记账精度，不得放大为整轮降级。
        # 返回值核对（code-review item b17651bcb4ee，比照
        # _escalate_dedup_resynthesis 的落盘事实核对范式）：条目缺失/被并发
        # 删除时 update_spec 返回 False 而不抛异常，静默跳过零留痕会使
        # baseline 滞留、下轮 token 差量重复记账——返回 False 时补 WARNING
        # 留痕（不改变「写失败不阻断采纳收尾」语义）。
        try:
            _update_ok = pipeline._context.state_machine.update_spec(
                spec_name,
                {
                    "_judge_token_delta": json.dumps(delta, ensure_ascii=False),
                    "_judge_token_baseline": json.dumps(cur, ensure_ascii=False),
                },
            )
            if not _update_ok:
                pipeline._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' token 增量记账未落盘（SPEC 条目缺失/被并发删除，"
                    f"不阻断采纳收尾；baseline 未推进，下轮 token 差量或重复记账）",
                )
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"'{spec_name}' token 增量记账写入失败（不阻断采纳收尾）: "
                f"{type(e).__name__}: {e}",
            )
    # fix-scheduled-reverify-survive-restart D1：重验执行落定（bug-found 分支
    # 见下；verified 分支经既有 update_spec 并入同款清零集）——排程重验窗口
    # 已消费（重验已执行、裁决落定），等待态标记/来源与截止残留一并清零
    # （清零集单点 REVERIFY_STATE_RESET_FIELDS）。本单点覆盖主路径与 legacy
    # 车道两条 bug-found 采纳尾（两处均经 _record_verdict_adoption(spec,
    # "bug-found") 收口）；verified 落定侧与 fastlane.VERIFIED_RESET_FIELDS
    # 同源展开。
    if status == "bug-found":
        from core.state_machine import REVERIFY_STATE_RESET_FIELDS

        # 记账写点容错（code-review item 2b78c587195e，同上方 token 写点
        # 「写失败不阻断采纳收尾」口径）：清零落盘失败仅 WARNING 留痕——
        # 残留等待态标记由读侧消费与后续采纳清零点兜底，不中断采纳收尾。
        # 返回值核对（code-review item b17651bcb4ee，同上方 token 写点）：
        # 条目缺失/被并发删除时 update_spec 返回 False 而不抛异常，补
        # WARNING 留痕防静默漏清（不改变「写失败不阻断采纳收尾」语义）。
        try:
            _update_ok = pipeline._context.state_machine.update_spec(
                spec_name,
                dict(REVERIFY_STATE_RESET_FIELDS),
            )
            if not _update_ok:
                pipeline._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' 重验等待态清零未落盘（SPEC 条目缺失/被并发删除，"
                    f"不阻断采纳收尾；残留等待态标记由读侧消费与后续采纳清零点兜底）",
                )
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"'{spec_name}' 重验等待态清零写入失败（不阻断采纳收尾）: "
                f"{type(e).__name__}: {e}",
            )
    # verified 落定 = judge 重跑窗口关闭：judge_rerun_count 归零并解除
    # hard cap 冻结标记（与 _verify_fail_rounds 的清零点对齐，D1 同语义）；
    # 打回轮（bug-found）不清零——失败链中计数跨轮累计直至上限。
    if status == "verified":
        from core.state_machine import (
            IN_INCONCLUSIVE_REVERIFY_FIELD,
            JUDGE_CAP_EXEMPT_USED_FIELD,
            JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD,
            JUDGE_INCONCLUSIVE_CAP_ESCALATED_FIELD,
            JUDGE_INCONCLUSIVE_DISPATCHES_FIELD,
            JUDGE_REPAIR_CLAIMS_FIELD,
            JUDGE_REPAIR_LAST_SUMMARY_FIELD,
            JUDGE_REPAIR_REJECTED_FIELD,
            REVERIFY_STATE_RESET_FIELDS,
            SCENARIO_REPAIR_EXHAUSTED_FIELD,
        )

        # 记账写点容错（code-review item 2b78c587195e，同上方两写点
        # 「写失败不阻断采纳收尾」口径）：verified 落定的计数清零/旗标复位
        # 落盘失败仅 WARNING 留痕——残留计数的兜底由读侧防御式解析与
        # 人工复位清单承担，不中断采纳收尾链。
        # 返回值核对（code-review item b17651bcb4ee，同上方两写点）：条目
        # 缺失/被并发删除时 update_spec 返回 False 而不抛异常，补 WARNING
        # 留痕防静默漏清（不改变「写失败不阻断采纳收尾」语义）。
        try:
            _update_ok = pipeline._context.state_machine.update_spec(
                spec_name,
                {
                    "_judge_rerun_count": 0,
                    "_judge_cap_frozen": False,
                    # fix-recovery-path-blockers D4：场景原地修复预算耗尽轮次与
                    # _judge_rerun_count 同生命周期——verified 落定清零，使成功
                    # 后的新一轮验证重新获得「首次耗尽排程重验」的完整体验。
                    SCENARIO_REPAIR_EXHAUSTED_FIELD: 0,
                    # fix-judge-budget-counters-alignment D3：修复申报计数留痕
                    # 三字段（生命周期申报轮数/耗尽后拒收轮数/最近申报摘要）与
                    # _judge_rerun_count 同族清零点——verified 落定一并清零/清除
                    # （同一原子写），下一验证周期的申报历史从零起算。
                    JUDGE_REPAIR_CLAIMS_FIELD: 0,
                    JUDGE_REPAIR_REJECTED_FIELD: 0,
                    JUDGE_REPAIR_LAST_SUMMARY_FIELD: None,
                    # fix-env-exemption-exit-reachability D3：inconclusive 重验
                    # 预算隔离双字段与 _judge_rerun_count 同生命周期——verified
                    # 落定一并清零/清除（独立计数器归零、旗标清除），防旗标
                    # 泄漏使后续正常轮的 judge 派发持续被分流进隔离账。
                    JUDGE_INCONCLUSIVE_DISPATCHES_FIELD: 0,
                    IN_INCONCLUSIVE_REVERIFY_FIELD: False,
                    # 同机制去重旗标（judge_gate._judge_inconclusive_cap_escalate
                    # 写入）：独立计数器到顶升级告警「只发一次」的语义须限定在
                    # 单个 episode 内——verified 落定不清除会永久残留，后续新
                    # episode 再到顶时去重命中、人工升级告警被静默吞掉。与人工
                    # 复位清单（admin_actions._RETRY_COUNTER_RESETS）同形态清
                    # False；读侧为字符串防御式解析，STATE.md 往返安全。
                    JUDGE_INCONCLUSIVE_CAP_ESCALATED_FIELD: False,
                    # evo-judge-rerun-cap-repair-exempt 1.4：修复推进豁免
                    # 旗标与消费计数随 verified 落定清零/清除（与
                    # _judge_rerun_count 同族清零点，同一原子写）——新验证
                    # 周期豁免额度从零起算；置位点仍唯一 = 修复申报受理
                    # 记账（清零方向不构成人工/复位置位通道）。
                    JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD: False,
                    JUDGE_CAP_EXEMPT_USED_FIELD: 0,
                    # fix-scheduled-reverify-survive-restart D1：verified 落定 =
                    # 排程重验窗口已消费——等待态标记/来源与仍未来的截止残留
                    # 一并清零（与 bug-found 分支/unfreeze_spec/恢复路径拾起同源
                    # 清零集，fastlane.VERIFIED_RESET_FIELDS 展开同款）。
                    **REVERIFY_STATE_RESET_FIELDS,
                },
            )
            if not _update_ok:
                pipeline._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' verified 落定清零集未落盘（SPEC 条目缺失/被并"
                    f"发删除，不阻断采纳收尾；残留计数的兜底由读侧防御式解析与"
                    f"人工复位清单承担）",
                )
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"'{spec_name}' verified 落定清零集写入失败（不阻断采纳收尾）: "
                f"{type(e).__name__}: {e}",
            )


def _def_view(sc) -> dict:
    """场景定义视图归一：TestScenario（to_dict）与 dict 两形态统一为 dict。

    与 pipeline._parallel_plan_scenario_def 同口径（此处鸭子类型内联实现，
    避免模块级回引 pipeline 造成循环导入）。
    """
    if isinstance(sc, dict):
        return sc
    try:
        return sc.to_dict()
    except Exception:  # noqa: BLE001 — 异常形态返回空视图（fail-closed）
        return {}


def _round_definition_fingerprints(pipeline, spec_name: str) -> dict:
    """本轮定义指纹表（add-verify-lane-throughput 4.1 写读两侧同源）。

    写侧唯一可靠的定义源是本轮**冻结场景文件**：引擎判定 dict 只携带
    scenario_id/description/kind，steps/assertions 已不可考，直接对判定 dict
    取定义指纹会与读侧（prune 从同一文件 load 的 TestScenario.to_dict 投影）
    键集失配、四元组永不匹配、裁剪恒失效。重放同一冻结文件 ⇒ 两侧同形。

    重放失败返回空表（fail-closed：PASS 条目无 dfp 不入缓存，只损失效率
    不损正确性——缓存缺失只导致下轮全量重跑）。
    """
    from core.verify_engine.scenarios import load_scenarios
    from core.verdict_check import scenario_definition_fingerprint

    path = (
        Path(pipeline._context.project_root)
        / ".fenix"
        / "verify-progress"
        / _spec_dir_component(spec_name)
        / "test_scenarios.json"
    )
    try:
        scenarios = load_scenarios(path)
    except Exception:  # noqa: BLE001
        return {}
    by_sid: dict = {}
    for sc in scenarios or []:
        if sc is None:
            continue
        d = _def_view(sc)
        if not d:
            continue
        # 与 _persist_verdict_cache 写侧同口径（item 3b82fddd2988）：scenario_id
        # 缺省回退 id，两者皆缺跳过不入表——"#N" 下标占位键无任何消费路径
        # （persist 对 sid 缺失场景先行跳过不落缓存条目，读侧缓存键空间亦无
        # "#N" 形态），登记死键只徒增表体积。
        sid = str(d.get("scenario_id") or d.get("id") or "")
        if not sid:
            continue
        by_sid[sid] = scenario_definition_fingerprint(d)
    return by_sid


def _persist_verdict_cache(pipeline, spec_name: str, report: dict) -> None:
    """采纳成功后持久化跨轮裁决缓存（judge 效率治理 E，2026-09-06）。

    每个 non-PASS 已裁决场景记 {fingerprint, classification, evidence,
    assertion_triage}；下轮派发 judge 前由 prompt_builder 按指纹命中注入，
    命中场景免复现。

    add-verify-lane-throughput 4.1（design 决策 6）：PASS 场景同样入缓存
    （写侧此前显式跳过 pass——读侧「通过场景采信缓存」无数据可采信），
    条目补齐缓存键四元组分量（definition_fingerprint / build_fingerprint /
    verify_config_fingerprint，写入时计算）；non-PASS 条目一并补齐分量供
    后续消费。每轮整体重写（场景消失/变化自然出清）；分量计算失败落 ""，
    消费侧校验对 "" 一律不采信（fail-closed）；写盘失败静默（fail-open，
    缓存缺失只导致下轮全量重跑，不影响正确性）。
    """
    from core.verdict_check import (
        compute_build_fingerprint,
        compute_verify_config_fingerprint,
        scenario_fingerprint,
        save_verdict_cache,
    )

    project_root = pipeline._context.project_root
    build_fp = compute_build_fingerprint(project_root)
    config_fp = compute_verify_config_fingerprint(project_root)
    # 定义指纹从冻结场景文件重放（写读同源），不从判定 dict 取——判定 dict
    # 缺 steps/assertions 等定义键，投影与读侧失配（见 _round_definition_fingerprints）
    dfp_by_sid = _round_definition_fingerprints(pipeline, spec_name)
    cache = {}
    for sc in report.get("scenarios") or []:
        if not isinstance(sc, dict):
            continue
        # 与 _prune_rescan_scenarios / verdict_check 读侧同口径：scenario_id 缺省时回退 id，
        # 两者皆缺时跳过该场景不入缓存——裸 str(None) 会生成字面量 "None"
        # 键（可写盘但永远不被消费侧命中），三处口径漂移此处最弱。
        # _round_definition_fingerprints 对 sid 缺失场景同样跳过
        # （item 3b82fddd2988），写读两侧 sid 归一不再留 "#N" 死键漂移点。
        sid = str(sc.get("scenario_id") or sc.get("id") or "")
        if not sid:
            continue
        if sc.get("status") in ("pass", "passed"):
            # PASS 条目：无需 classification/evidence，采信判据只看四元组
            dfp = dfp_by_sid.get(sid, "")
            if not dfp:
                continue
            cache[sid] = {
                "status": "pass",
                "definition_fingerprint": dfp,
                "build_fingerprint": build_fp,
                "verify_config_fingerprint": config_fp,
            }
            continue
        cls = sc.get("classification")
        if not cls:
            continue  # 未裁决条目不入缓存
        fp = scenario_fingerprint(sc)
        if not fp:
            continue
        cache[sid] = {
            "fingerprint": fp,
            "classification": cls,
            "evidence": sc.get("evidence"),
            "assertion_triage": sc.get("assertion_triage"),
            "definition_fingerprint": dfp_by_sid.get(sid, ""),
            "build_fingerprint": build_fp,
            "verify_config_fingerprint": config_fp,
        }
    save_verdict_cache(project_root, spec_name, cache)
    if cache:
        pipeline._context.logger.info(
            "pm_engine",
            f"跨轮裁决缓存已更新 '{spec_name}': {len(cache)} 个场景结论入缓存"
            f"（四元组分量 build={'✓' if build_fp else '✗'}/"
            f"config={'✓' if config_fp else '✗'}）",
        )


def _verified_verdict_persisted(pipeline, spec_name: str) -> bool:
    """该 spec 是否已落盘 verified 且场景集未变（verified 门判据，R2）。

    数据源 = ``.fenix/verify-progress/<spec>/verdict_stability.json``
    （框架自有裁决持久化，**不被主树共享 .fenix-run-result.json 的
    implementer status=success 残留污染**——共享文件读侧会把残留当验证
    裁决，verified 门必须依赖自有缓存而非共享文件）：

    最近一轮裁决为 verified 且当前 spec 戳（spec.md+scenarios.json 哈希）
    与落盘戳一致（场景集未变）→ True。
    """
    from core.verify_report import (
        read_verdict_stability,
        compute_spec_stamp,
    )

    data = read_verdict_stability(pipeline._context.project_root, spec_name)
    if not isinstance(data, dict):
        return False
    rounds = data.get("rounds")
    if not isinstance(rounds, list) or not rounds:
        return False
    latest = rounds[-1]
    if not isinstance(latest, dict) or latest.get("status") != "verified":
        return False
    current_stamp = compute_spec_stamp(pipeline._context.project_root, spec_name)
    if not current_stamp:
        return False
    return current_stamp == data.get("stamp")


def _verified_gate_refuses(pipeline, spec_name: str, target: str) -> bool:
    """verified 一次性放行门：已 verified 且场景集未变 → 拒绝降级为 target。

    在裁决应用出口（bug-found 打回 / blocked 升级前）调用。返回 True =
    已拒绝（调用方应 return，不推进降级迁移）；返回 False = 无 verified
    缓存或场景集已变，正常流程。
    """
    if not pipeline._verified_verdict_persisted(spec_name):
        return False
    pipeline._context.logger.warning(
        "pm_engine",
        f"verified 放行门: '{spec_name}' 已 verified 且场景集未变，"
        f"拒绝被覆盖为 {target}（judge-rerun-stability R2，一次性放行）",
    )
    return True
