# 提案：升级告警终态自动收口扩容

## 背景

框架已有告警终态对账机制：core/admin_monitor.py:5487 _run_alert_lifecycle 每轮巡检（缺省 ≤5 分钟）经 core/alert_lifecycle.py find_resolvable→evaluate_alert→AdminStore.auto_resolve 实现「诉求 SPEC 终态即自动收口」，并有 tests/test_alert_supersede.py 单测固化。但准入被封闭注册表 _SIGNAL_CONDITIONS（core/alert_lifecycle.py:147-174）锁死：仅九类在册，env_fix_receipt_unverified 与 verify_regression_missing 均不在册、也不在存量回填 BACKFILL_SIGNAL_TYPES（:91-95）；:130 注释自证「未列出的类型不写 trigger、永不自动闭环（保守默认）」。

fenixd-website 实证后果：台账 4 条 escalation 全部 handled=false——4d9d041fd54c（env_fix_receipt_unverified，2026-11-27T05:17:41Z 创建，告警对象 SPEC website-home-primary-pages 已于 05:08:25Z done，expected testing 迁移结构性不可能满足）滞留 37.5 小时；7eb7f1e8c368、9b0cbf8e7ebd、59a0dfb2818f 三条为死循环/孤儿收敛族升级，滞留 24.4 小时起。四条每日进日摘要「超 24h 未处理」（core/self_review.py:259 UNHANDLED_ESCALATION_AGING_HOURS=24，全量台账口径，11-27/11-28 两轮自省实测在跑），持续消耗人工注意力。同类失效升级 11-28 既有条目已独立认定（重验 22/22 全绿直达 done、回执被错标 receipt_landing=invalid），属复发形态。（评审补注 2026-12-05：上述四条 escalation 已于 2026-12-02T02:16Z 被同秒批量人工兜底 handled=true（handled_by=null），fenixd-website 台账现状不再滞留；机制缺口对未来复发仍然成立，本 SPEC 动机不受影响，验收不应以「fenixd-website 存量条目仍在场待收口」为可观测预期。）

## 目标

1. env_fix_receipt_unverified 注册进终态对账：诉求 SPEC 终态（done/pushed/archived）时自动 supersede 收口并留痕（handled_by=auto-resolve）。
2. 存量回填补齐：该类型扩进 BACKFILL_SIGNAL_TYPES，无 trigger 的历史条目按同条件评估收口。

## 非目标

- 收敛升级族不注册：spec=None 的孤儿处置收敛核查升级（如 59a0dfb2818f）保持 fail-closed 人工裁决，不按底层信号 handled 自动收口（否则架空死环人工出口防线，admin_monitor.py:9106-9140）。
- 不挂宽松条件 spec_terminal_or_unblocked（对非 blocked 在途 SPEC 一律判解除，会提前收口在途告警；alert_lifecycle.py:163-168 反例注释已钉死此坑）。
- 不动 env_fix_receipt_landed 判定双通道过窄的根因（判定单源 core/admin_monitor.py:1660 env_fix_receipt_landed：STATE 严格等值 expected_status + 前缀表 :177 按 expected_run_type 匹配 verify-/impl- 前缀 run 文件；属在途 evo-env-fix-reverify-linkage 的后续范围）。
- 不改九类既有注册条目的条件与行为。