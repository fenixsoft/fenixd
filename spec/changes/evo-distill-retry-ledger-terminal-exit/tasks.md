## Deliverables

```yaml
- path: core/knowledge.py
  kind: modify
- path: tests/test_distill_retry_ledger_terminal_exit.py
  kind: new
```

## 1. 台账行归因签名注记

- [ ] 1.1 core/knowledge.py：蒸馏重试台账行登记时从失败 run 的 stderr 尾部提取归因签名（沿用 unrecognized_model 等既有形态标识），以行内注记形态写入 todo.md 台账行（含登记时刻，不破坏人工可读与勾选语义）。
- [ ] 1.2 core/knowledge.py：_stale_distill_retry_lines 解析兼容新注记字段，注记不参与勾选/移除判定。

## 2. 终局出口两通道

- [ ] 2.1 core/knowledge.py：check_retry_ledger_age 消费点实现判决复审改判——归因属已知瞬态误判面（清单取自知识页登记）且同模型登记时刻后有成功 run 档案证据时，改判该行重入 .fenix/knowledge-distill-pending.json 队列并注记留痕；双证据缺一不改判。
- [ ] 2.2 core/knowledge.py：实现龄期封顶挂起——不重试且 pending 无对应批次的行龄期超 14 天转 suspended、跳过催办发射并注记；行内注记复位后重新计入催办。

## 3. 测试

- [ ] 3.1 tests/test_distill_retry_ledger_terminal_exit.py：覆盖改判双证据命中/缺失两分支、封顶挂起与复位、归因非瞬态面保守反例、注记与勾选语义兼容。
