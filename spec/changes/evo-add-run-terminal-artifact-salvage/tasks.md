## Deliverables

```yaml
- path: core/agent_runner/maintenance_runs.py
  kind: modify
- path: core/self_review.py
  kind: modify
- path: tests/test_daily_self_review.py
  kind: modify
```

## 1. 终态产物保全

- [ ] 1.1 core/agent_runner/maintenance_runs.py：run_self_review 终态路径（1509-1510 区域）在删除产物前插入分流——data 非空且 success=False 时保留产物副本（run_id 命名）并在结果携带保全元数据（run_id 与归档事件流 Write 行号）；admin 车道同型坐标（702/711/828）一并处理
- [ ] 1.2 core/self_review.py 失败分支（2492-2502 区域）与告警（_record_failure_alert）：告警 payload 附「产物已产出未采纳」标记、run_id、归档事件流 Write 行号与捞回指引；不自动采纳（台账零改写、锚点不推进）

## 2. 测试

- [ ] 2.1 tests/test_daily_self_review.py：判死保留副本、告警保全元数据、台账零改写、零产物 error 行为不变、success 采纳与终态清理不回归五例