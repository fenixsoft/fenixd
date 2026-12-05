## Deliverables

```yaml
- path: core/admin_monitor.py
  kind: modify
- path: core/agent_runner/latency.py
  kind: modify
- path: core/agent_runner/runner.py
  kind: modify
- path: tests/test_run_stall_budget_warning.py
  kind: new
```

## 1. 单 run 停滞越线信号与计数口径

- [ ] 1.1 core/admin_monitor.py：终态盘点新增单 run 累计判据——latency_stall_total_seconds>300 或停滞占墙钟>50%（墙钟由 run 起止时戳计算，不依赖可为 null 的 duration_seconds）即落 warning 级信号（写入参照 _emit_lane_stall_daily_signal/merge_signal 形态），success 终态不豁免本档
- [ ] 1.2 core/agent_runner/latency.py：60~120 秒停滞轮计入 info 计数（保持无逐轮事件行），汇总行 warning/info 计数同步透传
- [ ] 1.3 core/agent_runner/runner.py：收尾段 stats 组装按计数口径小改，保证 run_metrics 与汇总行一致

## 2. 测试

- [ ] 2.1 tests/test_run_stall_budget_warning.py：覆盖四例——累计 >300s 触发 warning 信号、占比 >50% 触发、低停滞 run 不触发、60~120 秒轮计入 info 计数且不产生逐轮事件行