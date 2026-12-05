## Deliverables

```yaml
- path: core/agent_runner/maintenance_runs.py
  kind: modify
- path: core/agent_runner/result_gate.py
  kind: modify
- path: core/self_review.py
  kind: modify
- path: tests/test_daily_self_review.py
  kind: modify
```

## 1. 终态产物保全

- [ ] 1.1 core/agent_runner/maintenance_runs.py：`run_self_review`（:1403）终态 :1590-1591 的「读→删」之间插入分流——`data` 含有效内容（与零产物硬门 :1611-1617 同谓词，含 :1593-1601 的 resolved 归一）且 `success=False` 时，把 `out_path` 改名 `<out>.failed` 留档后删原路径；副本已存在追加 `-<n>` 防覆盖；`SelfReviewResult` 携带 `salvage_path`。admin 车道（读 :781 / 删 :907）同型留档 `<disp>.failed`，`AdminDisposition` 携带 `salvage_path`（不改其告警通道）。
- [ ] 1.2 core/agent_runner/result_gate.py：`SelfReviewResult`（:326）与 `AdminDisposition`（:239）各增 `salvage_path: str = ""` 字段，`AdminDisposition.to_dict`（:305-323）同步输出该键；存量构造零迁移。
- [ ] 1.3 core/self_review.py 失败分支（:2503-2514）与 `_record_failure_alert`（:3671）：新增可选 `salvage_path`/`run_id` 形参，告警 `description`/`evidence`/`recommended_action` 附「产物已产出未采纳」标记、保全副本路径与读取指引；不自动采纳（台账零改写、锚点不推进）。不做 run jsonl 行号扫描。

## 2. 测试

- [ ] 2.1 tests/test_daily_self_review.py：判死留档、告警保全路径、台账零改写、零产物不触发留档、success 采纳与终态清理不回归五例；同日重跑副本不覆盖一例（沿用 :785/:799/:818 既有 out 生命周期用例形态）。
