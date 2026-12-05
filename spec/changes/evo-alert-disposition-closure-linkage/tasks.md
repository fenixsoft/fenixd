## Deliverables

```yaml
- path: core/admin_store.py
  kind: modify
- path: core/admin_monitor.py
  kind: modify
- path: core/admin_auto_exec.py
  kind: modify
- path: core/dashboard/data/spec_archive.py
  kind: modify
- path: core/worktree_manager/stray_wip.py
  kind: modify
- path: bin/fenix_archive.py
  kind: modify
- path: tests/test_alert_disposition_closure.py
  kind: new
```

## 1. disposition 闭合通道

- [x] 1.1 core/admin_store.py：新增 close_dispositions_for_run（镜像 close_escalations_for_run 的匹配与 close_cause 审计写法），按 admin_run_id 匹配同组 disposition（pending 中标记与终态记录）；无 admin_run_id 返回 0。mark_handled 匹配条件放宽至 disposition-aging 子集（actor=aging-watch 且 action_taken 以 aging-escalated: 开头），其余 disposition 维持只读。
- [x] 1.2 core/admin_monitor.py：_invoke_administrator 收尾闭合块在处置 result 为 resolved/partially-resolved 时调用 close_dispositions_for_run；调用点置于 append_admin_final 之后（同现闭合块位置），确保同组终态记录已落盘可被纳入。
- [x] 1.3 core/worktree_manager/stray_wip.py 与 core/admin_store.py：stray_wip 候选收集 records 过滤由 kind ∈ (SIGNAL, ESCALATION) 扩为并入未 handled 的 kind=DISPOSITION（disposition 只作跟随候选、不独立判定覆盖）；aging 痕按 disposition.alert_id→同族 escalation→「指纹=」token 关联到命中 signal 后，将其 id 并入 resolutions；auto_resolve_claim kind 门仅对该批 id 放宽，写 resolve_note 注记（带覆盖提交 SHA、保留人工追认位）。关联不上的 disposition 逐位保留。

## 2. 既有滞留补齐、终态源头堵口与归档联动

- [x] 2.1 core/admin_store.py + core/admin_monitor.py：新增幂等对账（store 层 helper + scan_once 每轮调用一次）——按 admin_run_id 分组，组内存在 result ∈ (resolved, partially-resolved) 终态记录时，关闭该组全部未 handled 的 disposition（pending 与终态记录本体，写 close_cause）；组内终态仅 failed/escalated 或无终态兄弟的在飞组逐位保留；已 handled 不动，重复运行零写回。
- [x] 2.2 core/admin_auto_exec.py：_maybe_aging_escalate 在年龄计算前加关联 spec 存在性/终态预检（STATE 查询或 TERMINAL_SPEC_STATUSES 同口径）；spec 缺失/None/global 视为无法确认维持既有升级；主体已终态即跳过升级，并按 alert_id+actor=aging-watch+action_taken 前缀静默闭合 aging 派生的未处理 DISPOSITION 痕迹（不关闭源 escalation/signal）。
- [x] 2.3 core/dashboard/data/spec_archive.py：archive_spec 成功路径接入归档专用告警联动——给 _close_linked_alerts 增加通道参数（或拆归档专用 helper），写独立注记与独立 handled_by（如 SPEC_ARCHIVED_BY），禁止复用「已软删除」文案；关闭谓词仍走 close_alerts_for_deleted_spec。bin/fenix_archive.py::archive_change 成功路径同判据对齐。

## 3. 测试

- [x] 3.1 tests/test_alert_disposition_closure.py：覆盖以下场景——①disposition-aging 子集人工清账与非子集只读反例；②admin 处置 resolved/partially-resolved 收尾后同 run 组 pending+终态记录联动闭合且 close_cause 留痕，并断言调用点在 append_admin_final 之后；③stray_wip 候选收集扩至 disposition 后的关联收口注记（含覆盖提交 SHA），及关联不上的条目保留；④既有滞留对账：resolved 组内 pending 被关闭、failed/escalated 组保留、重复执行零写回；⑤aging 终态预检：主体终态跳过并只关 aging 派生的 DISPOSITION 痕迹、源告警不动，spec 缺失时维持原行为；⑥archive_spec 联动闭合 escalation/signal 且注记/handled_by 非「已软删除」语义；⑦mark_handled 放宽后既有 ESCALATION 调用方行为不变。
