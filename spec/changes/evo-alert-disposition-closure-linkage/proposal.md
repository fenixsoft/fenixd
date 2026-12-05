# 提案：告警处置条目闭合与终态联动补全

## 背景

告警台账（.fenix/admin_alerts.json）中 kind=disposition 的记录（aging 升级产物与 admin 处置留痕）目前没有任何闭合通路：软删除联动（add-spec-softdelete-alert-linkage，已交付 pushed）与周期自动闭环（alert_lifecycle）的 kind 门都只放 escalation/signal；人工「标记已处理」端点对 disposition 恒不匹配。2026-11-29 复核实锤两处后果：

1. 已终态 spec evo-fix-self-review-window-gap 的两条 aging 处置记录（60b032af99b0 major / b1b142eb677a critical）滞留约 12 天 handled=False——主体 spec 于 2026-11-16T15:15Z 已终态，aging 升级器（core/admin_auto_exec.py _maybe_aging_escalate :843-954）无关联 spec 终态预检，在其后 1.45h/5.45h 继续加码产生 disposition 记录，此后无任何出口。
2. 散件 WIP 链「问题已解、告警不灭」：基线 signal 已核销（resolve_note 载覆盖提交 SHA）、主树干净，而链上 4 条 disposition 记录（f65493462940/aa6b451d461d/147a0eaa0ae4/9b42a5bacd66）滞留；核销面 auto_resolve_claim（core/admin_store.py:1847）只放 SIGNAL，处置闭环联动 close_escalations_for_run 只盖 escalation，全库清账 API 零个可触 disposition，dashboard 人工端点（core/dashboard/data/admin_alerts.py:204-222）亦死胡同。

既有边界声明：add-spec-softdelete-alert-linkage proposal 明文排除 archive_spec 通道语义与 disposition 台账；evo-add-stray-wip-claim-reconcile proposal 排除 disposition 时引用的「既有链上台账机制」经复核不存在（排除依据失实）。归档通道（archive_spec，core/dashboard/data/spec_archive.py:624）对 escalation/signal 也无联动（_close_linked_alerts 仅 abandon 通道 :557/:580 两处调用）。

## 目标

补全告警生命周期闭合的四条通路：

1. disposition 闭合 API：core/admin_store.py 新增 close_dispositions_for_run（比照 close_escalations_for_run :1460，写 close_cause 审计）；mark_handled（:1197，匹配点 :1205）放宽至「disposition-aging 子集」（actor=aging-watch 且 action_taken 以 aging-escalated: 开头的记录），使 dashboard 人工端点可清账该子集（其余 disposition 记录维持只读留痕）。
2. 处置闭环联动：AdminMonitor._invoke_administrator（core/admin_monitor.py:10078 起，闭合块 :10423-10440）在处置 result 为 resolved/partially-resolved 时，经新 API 联动闭合同链 pending 处置中标记与终态处置记录。
3. 核销面放宽：auto_resolve_claim（core/admin_store.py:1816，kind 门 :1847）对同指纹 disposition 条目放宽——指纹收编入库（覆盖提交在案）时联动收口或注记（resolve_note 带覆盖提交 SHA、保留人工追认位）。
4. 升级器终态预检 + 归档通道联动：_maybe_aging_escalate 在年龄计算（:870）前核验关联 spec 存在性与终态，主体已终态即跳过升级并静默闭合关联 pending 留痕；archive_spec 成功路径接入 _close_linked_alerts（镜像 abandon 通道 :557/:580）。

## 非目标

- 不改动 escalation/signal 既有联动与周期闭环语义（add-spec-softdelete-alert-linkage 交付面维持）。
- 非 aging 子集的 disposition 记录（人工处置留痕本体）不开放无差别改写，仅经第 2/3 条触发面按链路收口，保留审计与人工追认位。
- 不改动 aging 升级档位与阈值。

## 交付物

- core/admin_store.py、core/admin_monitor.py、core/admin_auto_exec.py、core/dashboard/data/spec_archive.py、core/worktree_manager/stray_wip.py、bin/fenix_archive.py 修改。
- tests/test_alert_disposition_closure.py 新增。

## 验收

1. disposition-aging 子集记录可经 dashboard 人工端点清账；非子集 disposition 维持只读。
2. admin 处置 resolved/partially-resolved 收尾后同链 disposition 记录联动闭合且 close_cause 留痕。
3. 指纹收编入库后同指纹 disposition 条目被收口或注记（含覆盖提交 SHA）。
4. 主体 spec 已终态时 aging 升级器跳过并静默闭合关联 pending；归档操作联动闭合关联 escalation/signal 告警。
