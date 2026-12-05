## Deliverables

```yaml
- path: core/agent_runner/latency.py
  kind: modify
- path: core/agent_runner/runner.py
  kind: modify
- path: core/admin_monitor.py
  kind: modify
- path: tests/test_run_latency_stats.py
  kind: modify
- path: tests/test_api_stall_signal_grading.py
  kind: modify
- path: tests/test_api_stall_disposition.py
  kind: modify
- path: core/self_review.py
  kind: reference
- path: tests/test_lane_stall_accounting.py
  kind: reference
```

## 1. 盲区档判定与计数

- [ ] 1.1 core/agent_runner/latency.py：新增收尾盲区判定纯函数与常量（单 run 累计停滞 >300 秒或占墙钟 >50% 命中），60~120 秒停滞档位常量与 info 计数规则一并定义
- [ ] 1.2 core/agent_runner/runner.py：8033 行起分级门控分支内为 60~120 秒样本补 info 桶递增（不改变既有 ≥120 秒路径与重置语义）；汇总行发射处（format_latency_summary 注入点）补输出单 run 累计停滞占墙钟比
- [ ] 1.3 core/admin_monitor.py：新增收尾盲区检测函数（消费终态 run_metrics 行的 latency_stall_total_seconds 与 duration_seconds，success 终态不豁免本档）；新 signal_type 登记进既有登记表（severity 映射与处置指引文案）

## 2. 测试

- [ ] 2.1 tests/test_run_latency_stats.py：覆盖盲区形态（多轮 64~118 秒停滞、无单轮≥120 秒）收尾 warning 发出与 info 计数；同步更新汇总行格式存量断言
- [ ] 2.2 tests/test_api_stall_signal_grading.py：60~120 秒档进 info、不进 warning 分级的契约
- [ ] 2.3 tests/test_api_stall_disposition.py：success 终态下盲区档仍触发（区别于既有升级档豁免）；11-27 形态（140.8 秒/34.1%）不触发的反例