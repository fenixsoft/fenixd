# 运维徽标计数与链人工队列零数据错位（链终点上升件裁决桶缺注册）

## 背景

用户报障：运维菜单 badge 显示 2 条待办，进入运维页（缺省落地「处置链」页签）后人工队列无任何数据。排查发现 badge 的 2 与链队列的 2 是**两批不同告警**，且链队列的 2 条因裁决桶缺注册被前端口径过滤整卡隐藏。

## 结论（当前事实）

- 徽标口径（`core/dashboard/static/src/hooks/useOpsAlertBadge.ts`，ops-alert-badge）：未处理且 choices 非空的告警数，数据源 `GET /api/alerts`。当前 2 条 = dsh-plugins 的 `token_budget`（注册桶，choices=3，直落路径不在链上），只在「告警记录」页签可见。
- 链人工队列口径（`core/dashboard/static/src/pages/activities/components/ChainPanel.tsx:800-808`，2026-11-13 用户指令）：只显 choices 非空的链上升件；choices 为空属「普通告警」留在告警记录页签。当前链 queue 有 2 条未收口上升件（Fenix Harness 的 `verify_repeat_failure`、dsh-plugins 的 `scenario_defect_reroute_exhausted`），但 `choices=None` → 过滤后队列=0，整卡不渲染。
- 根因：链时代新增的升级面 signal_type（`verify_repeat_failure`、`scenario_defect_reroute_exhausted`，另有 `scenario_defect_reroute_stoploss` 等同族）**未登记裁决桶**（`core/dashboard/data/adjudication_choices.py`），违背 adjudication-choices-registry「升级信号发射面新增 signal_type 时注册表 MUST 同步登记桶：缺桶是结构性空转」；同时违背 escalation-chain「上升件必附全链痕迹（…剩余 choices）」「告警附 Admin 尝试痕 + Arbiter 台账五段 + choices」契约。choices 快照单点在 `core/pm_engine/family.py:2468-2472`（`choices_for` 空集则不写字段）。
- 连带失效面：① 人工裁决闭环结构性不可达——`core/dashboard/routes/alert_routes.py` `_api_alert_resolve` 对「快照与注册表双空」的 choice_id 请求直接 400，这两条件在告警记录页签也只能「标记已处理」静音；② 链终点自动执行（adjudication-auto-exec）无从谈起——无 choices 即无推荐档位；③ badge 与页面待办数永远对不上（badge 计有选项件、队列滤空选项件，缺桶件两边都不出现）。
- 同类暴露面（未逐一取证，登记备用）：升级面还存在其他未注册 signal_type（`impl_budget_exempt_loop`、`spec_delivered_no_content`、`ghost_entry_reclaimed`、`verify_redo_exhausted`、`verdict_*` 族、`verify_uniform_failure`、`verifier_infra_death`、`stale_code_dangling_timeout`、`env_fix_receipt_unverified` 等），是否全部需要人工裁决桶按各信号语义逐个判定，不必然全部登记。

## 证据

- `GET /api/alerts`（dashboard 127.0.0.1:8787）：total_unhandled=6，choices 非空仅 2 条 token_budget（id=47e860962522、cdec9295119e，chain=null）；`verify_repeat_failure`（104d1200115c）/`scenario_defect_reroute_exhausted`（e3d217294903）choices=None。
- `GET /api/chain`：summary queue=2，queue 两项即上述 104d1200115c（endpoint_kind=arbiter-escalated）与 e3d217294903（endpoint_kind=arbiter-dead-man），choices 均 null。
- 写入侧：`core/pm_engine/escalation_chain.py:2210` → `family.py:2318 _send_human_escalation_alert`（choices 快照注册表）与降级直写 `_fallback_write_escalation`（同款快照）；两信号均不在 `ADJUDICATION_CHOICES`。
- 契约锚点：`spec/knowledge/domains/admin-ops/adjudication-choices-registry.md`（MUST 同步登记桶 / 缺桶结构性空转 / alert-resolve 400）、`escalation-chain.md`（上升件必附 choices、链终点件=给人类的裁决包）、`ChainPanel.tsx:800-808`（2026-11-13 队列口径注释）。

## 修复方向（供立项/热修决策，未实施）

1. 注册裁决桶（正路）：为两个链终点信号设计有实弹证据支撑的人工出口选项集并入注册表（注意跨桶单源常量一致性自检、risk_tier 三档、人类专属排除集交互）；`verify_repeat_failure` 的现实出口含「合并收口+解冻」属人类拍板动作，选项集设计需先回答执行器动词边界。
2. 队列口径修订（需用户定调，改动 2026-11-13 口径）：链终点上升件（`e.chain` 在场）视作裁决包进队列，即使 choices 暂空。
3. 徽标与页面口径对齐（独立小改）：badge 已计「告警记录」页签的裁决件，而落地页签是处置链——至少交付层可考虑点击徽标直达告警记录页签。
