# 能力：alert-lifecycle-closure（告警生命周期闭合联动）

## 概述

告警台账三类记录（escalation/signal/disposition）的闭合通路矩阵：escalation 与 signal 已有软删除联动、周期闭环与核销面；disposition（aging 升级产物与处置留痕）在本能力补全前无任何闭合通路。

## 规则

- R1 disposition-aging 子集（actor=aging-watch 且 action_taken 以 aging-escalated: 开头）MUST 可经人工清账端点闭合；其余 disposition 记录仅可经 R2/R3/R7 链路触发面闭合，不开放无差别改写。
- R2 admin 处置收尾 result 为 resolved/partially-resolved 时，MUST 按 **admin_run_id** 联动闭合同 run 组的 pending 处置中标记与终态处置记录，写 close_cause 审计（closed_by_disposition 族）。触发点 MUST 在终态 DISPOSITION 落盘（append_admin_final）之后；无 admin_run_id 的记录不纳入本规则。
- R3 散件 WIP 指纹收编入库（本轮命中 signal 的文件集被基线后提交覆盖且工作区 clean）时，与命中指纹链关联的未处理 disposition 条目 MUST 被收口或注记（resolve_note 携带覆盖提交 SHA，保留人工追认位）。关联键显式限定：aging 痕经 disposition.alert_id→同族 escalation→「指纹=」evidence token 回溯到命中 signal；admin pending/终态痕无 alert_id，归 R2/R7 按 admin_run_id 收口，不纳入 R3。disposition 不独立判定覆盖；关联不上的条目逐位保留。
- R4 aging 升级器 MUST 在升级前核验关联主体存在且未终态；主体已终态即跳过升级，并静默闭合由 aging 派生且未处理的 DISPOSITION 痕迹（按 alert_id=源告警 id + actor=aging-watch + action_taken 前缀定位）。MUST NOT 因主体终态自动关闭源 escalation/signal——源告警是否仍需人工判断不由终态单独决定。关联 spec 缺失/None/global 时视为「无法确认」，维持既有升级行为。
- R5 SPEC 归档（archive_spec）成功路径 MUST 联动闭合关联 escalation/signal 告警（对齐 abandon 通道既有语义）。归档通道 MUST 使用区别于软删除的注记与 handled_by（如 SPEC_ARCHIVED_BY），MUST NOT 写「已软删除」文案；关闭谓词复用 close_alerts_for_deleted_spec（spec 名精确匹配、escalation/signal 双 kind、跳过 global）。
- R6 全部联动闭合 MUST 留痕（close_cause/handled_at/注记），不静默删改记录本体，不覆盖已 handled 条目。
- R7 既有滞留链 MUST 可被幂等对账补齐：按 admin_run_id 分组，组内存在 result ∈ (resolved, partially-resolved) 终态记录时，关闭该组全部未 handled 的 disposition（pending 与终态记录本体），写 close_cause；组内终态仅 failed/escalated、或无终态兄弟的在飞组 MUST 逐位保留。对账每轮重跑零写回（已 handled 条目不动）。

## 交互

- 与 add-spec-softdelete-alert-linkage：abandon 通道联动维持；本能力把同语义扩展到 archive 通道，并区分归档/软删除的注记与 handled_by。
- 与 evo-add-stray-wip-claim-reconcile：SIGNAL 核销面维持；本能力把同指纹收口扩展到与命中链关联的 disposition 条目（stray_wip 候选收集须扩至未处理 disposition）。
- 与 evo-register-warning-stale-triage-bucket：triage 分诊面不受影响。
