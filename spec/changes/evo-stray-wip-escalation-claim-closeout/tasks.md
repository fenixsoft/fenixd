## Deliverables

```yaml
- path: core/worktree_manager/stray_wip.py
  kind: modify
- path: core/admin_store.py
  kind: modify
- path: tests/test_stray_wip_escalation_closeout.py
  kind: new
```

## 1. 认领复查扩围与升级条目写回

- [ ] 1.1 core/worktree_manager/stray_wip.py：_claim_reconcile_locked 的候选收集从 kind==SIGNAL 扩至「同 signal_type、handled=False 的 escalation 条目」——escalation 不独立判定，跟随本轮已判命中的同域 signal 条目（文件集与 created 基线均复用 signal 条目，不按 escalation 自身基线重判）；disposition 留痕条目维持排除
- [ ] 1.2 core/admin_store.py：新增 escalation 族认领写回路径（形态参照 auto_resolve_claim 与 close_escalations_for_run），复查命中时将 escalation 条目 severity 降为 info、写 close_cause 署名与含佐证 commit hash 的「标的物已消解」注记，handled 保持 False 待人工确认

## 2. 测试

- [ ] 2.1 tests/test_stray_wip_escalation_closeout.py：覆盖三例——指纹文件集全部入库后同族 escalation 被降级注记（severity=info、注记含 commit hash、handled 仍 False）；disposition 条目不被写回；部分文件未入库不写回