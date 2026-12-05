# 提案：告警处置条目闭合与终态联动补全

## 背景

告警台账（.fenix/admin_alerts.json）中 kind=disposition 的记录（aging 升级产物与 admin 处置留痕）目前没有任何闭合通路：软删除联动（add-spec-softdelete-alert-linkage，已交付 pushed）与周期自动闭环（alert_lifecycle）的 kind 门都只放 escalation/signal；人工「标记已处理」端点对 disposition 恒不匹配。2026-11-29 复核实锤两处后果：

1. 已终态 spec evo-fix-self-review-window-gap 的两条 aging 处置记录（60b032af99b0 major / b1b142eb677a critical）滞留约 12 天 handled=False——主体 spec 于 2026-11-16T15:15Z 已终态，aging 升级器（core/admin_auto_exec.py:889-1015）无关联 spec 终态预检，在其后 1.45h/5.45h 继续加码产生 disposition 记录，此后无任何出口（2026-12-05 复核：所引具体 id 已不在现库，结构缺口仍成立，现库另有 12 条 pending disposition 可作等价实证）。
2. 散件 WIP 链「问题已解、告警不灭」：基线 signal 已核销（resolve_note 载覆盖提交 SHA）、主树干净，而链上 4 条 disposition 记录（f65493462940/aa6b451d461d/147a0eaa0ae4/9b42a5bacd66）滞留；核销面 auto_resolve_claim（core/admin_store.py:1847）只放 SIGNAL，处置闭环联动 close_escalations_for_run 只盖 escalation，全库清账 API 零个可触 disposition，dashboard 人工端点（core/dashboard/data/admin_alerts.py:260-277）亦死胡同。

既有边界声明：add-spec-softdelete-alert-linkage proposal 明文排除 archive_spec 通道语义与 disposition 台账；evo-add-stray-wip-claim-reconcile proposal 排除 disposition 时引用的「既有链上台账机制」经复核不存在（排除依据失实）。归档通道（archive_spec，core/dashboard/data/spec_archive.py:674）对 escalation/signal 也无联动（_close_linked_alerts 仅 abandon 通道 :607/:630 两处调用）。

## 目标

补全告警生命周期闭合的四条通路：

1. disposition 闭合 API：core/admin_store.py 新增 close_dispositions_for_run（比照 close_escalations_for_run :1482，按 admin_run_id 匹配、写 close_cause 审计）；mark_handled（:1219，匹配点 :1225）放宽至「disposition-aging 子集」（actor=aging-watch 且 action_taken 以 aging-escalated: 开头的记录），使 dashboard 人工端点可清账该子集（其余 disposition 记录维持只读留痕）。
2. 处置闭环联动 + 既有滞留补齐：AdminMonitor._invoke_administrator（core/admin_monitor.py:10426 起，闭合块 :10772-10792）在处置 result 为 resolved/partially-resolved 时，经新 API 按 admin_run_id 联动闭合同 run 组 pending 处置中标记与终态处置记录；另加一轮幂等对账，把已完成历史 run 中「有 resolved 终态兄弟」的滞留 pending 一并收口（failed/escalated 组保留）。
3. 核销面放宽：auto_resolve_claim（core/admin_store.py:1838，kind 门 :1869）对与命中指纹链关联的 disposition 条目放宽（stray_wip 候选收集须由 SIGNAL/ESCALATION 扩至未处理 disposition）——指纹收编入库（覆盖提交在案）时联动收口或注记（resolve_note 带覆盖提交 SHA、保留人工追认位）。
4. 升级器终态预检 + 归档通道联动：_maybe_aging_escalate 在年龄计算（:919）前核验关联 spec 存在性与终态，主体已终态即跳过升级并静默闭合 aging 派生的未处理 disposition 痕迹（不关闭源告警）；archive_spec 成功路径接入 _close_linked_alerts（镜像 abandon 通道 :607/:630，归档通道使用独立注记/handled_by）。

## 非目标

- 不改动 escalation/signal 既有联动与周期闭环语义（add-spec-softdelete-alert-linkage 交付面维持）。
- 非 aging 子集的 disposition 记录（人工处置留痕本体）不开放无差别改写，仅经第 2/3 条触发面按链路（admin_run_id / 命中指纹链）收口，含对已完成 run 的幂等对账，保留审计与人工追认位。
- 不改动 aging 升级档位与阈值。

## 交付物

- core/admin_store.py、core/admin_monitor.py、core/admin_auto_exec.py、core/dashboard/data/spec_archive.py、core/worktree_manager/stray_wip.py、bin/fenix_archive.py 修改。
- tests/test_alert_disposition_closure.py 新增。

## 验收

1. disposition-aging 子集记录可经 dashboard 人工端点清账；非子集 disposition 维持只读。
2. admin 处置 resolved/partially-resolved 收尾后同 run 组 disposition 记录联动闭合且 close_cause 留痕；已完成历史 run 的滞留 pending 在存在 resolved 终态兄弟时被幂等对账收口（failed/escalated 组保留）。
3. 指纹收编入库后与命中链关联的 disposition 条目被收口或注记（含覆盖提交 SHA），关联不上的条目保留。
4. 主体 spec 已终态时 aging 升级器跳过并静默闭合 aging 派生的未处理 disposition 痕迹（源告警不动）；归档操作联动闭合关联 escalation/signal 告警且注记/handled_by 不误标为「已软删除」。
