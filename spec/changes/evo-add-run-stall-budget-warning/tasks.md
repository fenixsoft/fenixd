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

- [x] 1.1 core/admin_monitor.py：终态盘点新增单 run 累计判据——latency_stall_total_seconds>300 或停滞占墙钟>50%（墙钟由 run 起止时戳计算，不依赖可为 null 的 duration_seconds；时戳不可得或墙钟≤0 时占比档跳过仅按绝对值档判）即落 warning 级信号（写入参照 _emit_lane_stall_daily_signal/merge_signal 形态，新 signal_type=run_stall_budget_warning、severity="warning" 不进 HUMAN_SEVERITIES），success 终态不豁免本档；**累计档评估 MUST 先于既有升级档 latency_max≤300 短路与 success 豁免短路（admin_monitor.py ~:4779-4797 两处 mark seen+continue），或以独立 seen 集独立判读**——旁置在短路之后会吞掉「单轮均≤300s 但累计越线」与「success 且累计越线」两场景；既有升级档/入账面 seen 语义不变
- [x] 1.2 core/agent_runner/latency.py：60~120 秒停滞轮计入 info 计数（保持无逐轮事件行），汇总行 warning/info 计数同步透传；**60~120s 区间在调用点旁路计数、不进 classify_round_stall**——既有 streak/分级口径（120s 线、连续 ≥2 轮 warning）零改动，防止 60~120s 连续样本把既有「孤立 120~300s 轮」的 streak 续成既有语义外逐轮 warning 行
- [x] 1.3 core/agent_runner/runner.py：收尾段 stats 组装按计数口径小改，保证 run_metrics 与汇总行一致

## 2. 测试

- [x] 2.1 tests/test_run_stall_budget_warning.py：覆盖六例——累计 >300s 触发 warning 信号、占比 >50% 触发、低停滞 run 不触发、60~120 秒轮计入 info 计数且不产生逐轮事件行、**单轮均 ≤300s 但累计 >300s 仍触发（防既有升级档短路吞场景）**、**success 终态且累计越线仍触发（success 豁免不外溢）**