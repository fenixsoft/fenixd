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

- [ ] 1.1 core/admin_store.py：新增 close_dispositions_for_run（镜像 close_escalations_for_run 的匹配与 close_cause 审计写法）；mark_handled 匹配条件放宽至 disposition-aging 子集（actor=aging-watch 且 action_taken 以 aging-escalated: 开头），其余 disposition 维持只读。
- [ ] 1.2 core/admin_monitor.py：_invoke_administrator 收尾闭合块在处置 result 为 resolved/partially-resolved 时调用 close_dispositions_for_run，联动闭合同链 pending 处置中标记与终态处置记录。
- [ ] 1.3 core/admin_store.py 与 core/worktree_manager/stray_wip.py：auto_resolve_claim 对同指纹 disposition 条目放宽——存在覆盖提交收编证据时收口或注记（resolve_note 带覆盖提交 SHA、保留人工追认位）。

## 2. 终态源头堵口与归档联动

- [ ] 2.1 core/admin_auto_exec.py：_maybe_aging_escalate 在年龄计算前加关联 spec 存在性/终态预检，主体已终态即跳过升级并静默闭合关联 pending 记录留痕。
- [ ] 2.2 core/dashboard/data/spec_archive.py：archive_spec 成功路径接入 _close_linked_alerts（镜像 abandon 通道调用点）；bin/fenix_archive.py 复制面对齐。

## 3. 测试

- [ ] 3.1 tests/test_alert_disposition_closure.py：覆盖 disposition-aging 子集人工清账与非子集只读反例、处置闭环联动、核销面收口注记、升级器终态预检、归档通道联动五组场景。
