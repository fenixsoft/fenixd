# 能力：alert-lifecycle-closure（告警生命周期闭合联动）

## 概述

告警台账三类记录（escalation/signal/disposition）的闭合通路矩阵：escalation 与 signal 已有软删除联动、周期闭环与核销面；disposition（aging 升级产物与处置留痕）在本能力补全前无任何闭合通路。

## 规则

- R1 disposition-aging 子集（actor=aging-watch 且 action_taken 以 aging-escalated: 开头）MUST 可经人工清账端点闭合；其余 disposition 记录仅可经 R2/R3 链路触发面闭合，不开放无差别改写。
- R2 admin 处置收尾 result 为 resolved/partially-resolved 时，MUST 联动闭合同链 pending 处置中标记与终态处置记录，写 close_cause 审计（closed_by_disposition 族）。
- R3 散件 WIP 指纹收编入库（覆盖提交在案）时，同指纹 disposition 条目 MUST 被收口或注记（resolve_note 携带覆盖提交 SHA，保留人工追认位）。
- R4 aging 升级器 MUST 在升级前核验关联主体存在且未终态；主体已终态即跳过升级并静默闭合关联 pending 记录留痕。
- R5 SPEC 归档（archive_spec）成功路径 MUST 联动闭合关联 escalation/signal 告警（对齐 abandon 通道既有语义）。
- R6 全部联动闭合 MUST 留痕（close_cause/handled_at/注记），不静默删改记录本体。

## 交互

- 与 add-spec-softdelete-alert-linkage：abandon 通道联动维持；本能力把同语义扩展到 archive 通道。
- 与 evo-add-stray-wip-claim-reconcile：SIGNAL 核销面维持；本能力把同指纹收口扩展到 disposition 条目。
- 与 evo-register-warning-stale-triage-bucket：triage 分诊面不受影响。
