# 设计：告警处置条目闭合与终态联动补全

## 现状坐标（2026-11-29 复核实测）

- kind 门收窄点：close_alerts_for_deleted_spec（core/admin_store.py:1537，kind 门 :1570）、alert_lifecycle 周期通道（core/dashboard/data/alert_lifecycle.py:252）、mark_handled（core/admin_store.py:1197，匹配点 :1205 仅 ESCALATION）。
- 处置闭环联动现状：AdminMonitor._invoke_administrator（core/admin_monitor.py:10078 起）闭合块 :10423-10440 仅调 close_escalations_for_run（core/admin_store.py:1460）。
- 核销面：auto_resolve_claim（core/admin_store.py:1816，kind 门 :1847 仅 SIGNAL），调用方 core/worktree_manager/stray_wip.py:940-1053；pending 处置中标记写点 core/agent_runner/maintenance_runs.py:581-597。
- 升级器：_maybe_aging_escalate（core/admin_auto_exec.py:843-954，年龄计算 :870-873），调用点过滤 :374-376。
- 归档通道：archive_spec（core/dashboard/data/spec_archive.py:624）成功路径零联动；_close_linked_alerts（:152）仅 :557/:580 两处 abandon 调用；bin/fenix_archive.py 同样无联动。
- dashboard 端点：mark_alert_handled（core/dashboard/data/admin_alerts.py:204-222）SIGNAL 走 mark_signal_handled、其余走 mark_handled，disposition 恒不匹配。

## 方案

1. close_dispositions_for_run 新增于 core/admin_store.py（镜像 close_escalations_for_run 结构），按 run 链路/指纹匹配 disposition 记录并写 close_cause。
2. mark_handled 匹配条件扩为 ESCALATION 或 disposition-aging 子集（actor=aging-watch 且 action_taken 以 aging-escalated: 开头）——dashboard 端点即通，无需新端点。
3. _invoke_administrator 闭合块在 resolved/partially-resolved 分支追加调用 close_dispositions_for_run。
4. auto_resolve_claim kind 门放宽为「同指纹 disposition 且存在覆盖提交收编证据」子集，写 resolve_note 注记（含覆盖提交 SHA）；调用方 stray_wip 探测插桩不变。
5. _maybe_aging_escalate 在 :870 年龄计算前加主体 spec 存在性/终态预检（STATE 活跃面查询），终态即跳过并静默闭合关联 pending 留痕。
6. archive_spec 成功路径调用 _close_linked_alerts（镜像 :557/:580）；bin/fenix_archive.py 复制面同查补点。

## 风险与对策

- disposition 记录是处置审计本体，过度自动改写会破坏留痕：闭合仅限 R1 子集与 R2/R3 链路触发面，全部写 close_cause/resolve_note 留痕，不删记录。
- 归档通道联动误关活跃告警：_close_linked_alerts 已有 spec 名匹配语义（abandon 通道同款），archive 通道复用不扩大匹配面。
- 升级器预检新增 STATE 查询的时延：预检仅在升级候选存在时触发，频次受既有扫描节拍约束。
