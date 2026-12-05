# 设计：告警处置条目闭合与终态联动补全

## 现状坐标（2026-12-05 复核实测；主树行号会随并行 SPEC 漂移，实现一律以符号名为准）

- kind 门收窄点：close_alerts_for_deleted_spec（core/admin_store.py:1559，kind 门 :1592 仅 ESCALATION/SIGNAL）、alert_lifecycle 周期通道（core/alert_lifecycle.py:252；注意不是 core/dashboard/data/ 下）、mark_handled（core/admin_store.py:1219，匹配点 :1225 仅 ESCALATION）。
- 处置闭环联动现状：AdminMonitor._invoke_administrator（core/admin_monitor.py:10426 起，闭合块 :10772-10792 仅调 close_escalations_for_run；终态 DISPOSITION 由 append_admin_final 在前一处落盘）。
- 核销面：auto_resolve_claim（core/admin_store.py:1838，kind 门 :1869 仅 SIGNAL），调用方 core/worktree_manager/stray_wip.py:940-1135。其候选收集的 records 过滤为 kind ∈ (SIGNAL, ESCALATION)（stray_wip.py:978-985）——**disposition 记录根本不进候选池**，故「调用方探测插桩不变」不成立，必须扩收集。pending 处置中标记写点 core/agent_runner/maintenance_runs.py:677-690（带 admin_run_id）。
- 升级器：_maybe_aging_escalate（core/admin_auto_exec.py:889-1015，年龄计算 :919-940），调用点过滤 core/admin_auto_exec.py:373-375（pending = kind=ESCALATION 且未 handled；源告警恒为 escalation）。aging 痕迹写点 :968-1000（actor=aging-watch、action_taken=aging-escalated:{level}、alert_id=源 escalation id、无 admin_run_id、result=aging）。
- 归档通道：archive_spec（core/dashboard/data/spec_archive.py:674）成功路径零联动；_close_linked_alerts（:152）现仅 soft_delete_spec 成功/部分完成两处调用（:607/:630）。bin/fenix_archive.py 同样无联动。
- dashboard 端点：mark_alert_handled（core/dashboard/data/admin_alerts.py:260-277）SIGNAL 走 mark_signal_handled、其余走 mark_handled，disposition 恒不匹配。
- 现状数据（2026-12-05 .fenix/admin_alerts.json）：12 条 result=pending 未 handled 的 disposition 均带 admin_run_id；其中 9 条的同 run 组内存在 resolved 终态兄弟，3 条组内仅 failed/escalated（应保留人工可见）。aging-watch 记录当前为 0（proposal 所引 4 个 id 已不在现库），但结构缺口（无任何 disposition 闭合 API）仍成立。

## 方案

1. close_dispositions_for_run 新增于 core/admin_store.py（镜像 close_escalations_for_run 结构）：按 **admin_run_id** 匹配 disposition 记录（同组 pending 中标记与终态记录一并收口），写 close_cause=CLOSED_BY_DISPOSITION 族。**不**匹配无 admin_run_id 的 aging 痕迹（aging 痕归 R1/R3）；无 admin_run_id 的入参返回 0。
2. mark_handled 匹配条件扩为 ESCALATION 或 disposition-aging 子集（actor=aging-watch 且 action_taken 以 aging-escalated: 开头）——dashboard 端点即通，无需新端点。其余 disposition 维持只读。既有调用方（self_review/token_budget/escalation_chain/family）传的都是自身新建 ESCALATION 的 id，id 唯一不会串门，语义无回归。
3. _invoke_administrator 闭合块在 resolved/partially-resolved 分支追加调用 close_dispositions_for_run。调用点 MUST 位于 append_admin_final 之后（终态记录先落盘，闭合才能把同组终态记录一并纳入）；置入现 :10772 闭合块同位置即可满足。
4. **既有滞留链补齐（新增，关键）**：close_dispositions_for_run 只在 run 收尾时触发，对已完成的历史 run 不回溯——proposal 场景 2 的既有滞留因此不会被 R2 清掉。增加一轮幂等对账：按 admin_run_id 分组，组内存在 result ∈ (resolved, partially-resolved) 的终态记录时，关闭该组内全部未 handled 的 disposition（pending 及终态记录本体），写 close_cause；组内终态仅为 failed/escalated（人工仍需知情）的逐位保留；无终态兄弟的在飞组保留。挂接点取 AdminMonitor.scan_once 每轮一次（store 层 helper 由 scan_once 调用）。现库 12 条中 9 条满足条件，3 条（failed/escalated）按保守面保留。
5. auto_resolve_claim kind 门放宽为「与命中指纹链关联的未处理 disposition 条目」子集，写 resolve_note 注记（含覆盖提交 SHA、保留人工追认位）。disposition 记录本身不携带指纹文件集/evidence，关联键 MUST 显式定义：
   - 先扩 stray_wip 候选收集：records 过滤从 kind ∈ (SIGNAL, ESCALATION) 扩为并入未 handled 的 kind=DISPOSITION；disposition 不独立判定覆盖，只作跟随候选；
   - 关联键（aging 痕）：disposition.alert_id 指向同族 escalation（`followers`），该 escalation 的「指纹=」evidence token 命中本轮 signal 时，把 disposition.id 加入 `resolutions`（store 侧放宽 kind 门仅对该批 id 生效）；
   - 关联键（admin 痕）：pending/终态 disposition 无 alert_id，改由 R2/R4 对账按 admin_run_id 收口，不纳入 R3；
   - 关联不上的 disposition 逐位保留（保守侧：不核销的代价是继续悬置）。
6. _maybe_aging_escalate 在年龄计算（:919）前加主体 spec 存在性/终态预检（经 core.state_machine 的 STATE 查询或 alert_lifecycle.TERMINAL_SPEC_STATUSES 同口径）。spec 缺失/None/global 时视为「无法确认」，维持既有升级行为不误跳过；主体已终态即跳过升级。「静默闭合关联 pending 留痕」限定为**由 aging 派生且未处理的 DISPOSITION 痕迹**（按 alert_id=rec.id + actor=aging-watch + action_taken 前缀定位）；MUST NOT 自动关闭源 escalation/signal——源告警是否仍需人工判断不由终态单独决定。
7. archive_spec 成功路径接入归档专用联动：_close_linked_alerts 现读取 result["archived"]/result["archive_path"] 并写「已软删除」文案，而 archive_spec 结果键为 from/to、无 archived——直接复用会写出错误注记。实现须给 _close_linked_alerts 增加通道参数（或拆出归档专用 helper），归档通道写独立注记与独立 handled_by（如 SPEC_ARCHIVED_BY）；关闭谓词仍复用 close_alerts_for_deleted_spec（spec 名精确匹配、escalation/signal 双 kind、跳过 global）。bin/fenix_archive.py::archive_change 成功路径同判据补点。

## 风险与对策

- disposition 记录是处置审计本体，过度自动改写会破坏留痕：闭合仅限 R1 子集、R2/R4 链路触发面与 R4 的 aging 痕，全部写 close_cause/resolve_note 留痕，不删记录、不覆盖已 handled 条目。
- 归档通道联动误关活跃告警：_close_linked_alerts 已有 spec 名匹配语义（abandon 通道同款）；archive 通道仅在归档成功（终态 spec）后触发，谓词不扩大。注记与 handled_by 必须区分归档与软删除，防审计误读为「已软删除」。
- 升级器预检新增 STATE 查询的时延：预检仅在升级候选存在时触发，频次受既有扫描节拍约束；spec 状态不可读时按「无法确认」不跳过（保守）。
- 既有滞留对账幂等：对账只改 handled 族字段、已 handled 逐位不动，每轮重跑零写回（mtime 不变）。
