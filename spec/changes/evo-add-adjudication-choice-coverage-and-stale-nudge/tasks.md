## Deliverables

```yaml
- path: core/dashboard/data/adjudication_choices.py
  kind: modify
- path: core/admin_monitor.py
  kind: modify
- path: core/self_review.py
  kind: modify
- path: tests/test_adjudication_choice_coverage_stale_nudge.py
  kind: new
- path: core/pm_engine/family.py
  kind: reference
- path: core/pm_engine/escalation_chain.py
  kind: reference
- path: core/admin_auto_exec.py
  kind: reference
- path: core/dashboard/data/admin_actions.py
  kind: reference
```

## 1. 注册表扩两类

- [ ] 1.1 core/dashboard/data/adjudication_choices.py：新增 env_fix_receipt_unverified 选项组（spec_scoped=True，二选：确认已修复→resolve 收口 / 环境仍阻塞→重派验证处置，risk_tier=state-advance）与 verify_regression_missing 全局选项组（spec_scoped=False，三选：停用车道 / 补最小测试体系 / 框架豁免，risk_tier=state-advance，desc 注明过渡 shim 让位关系），汇入 _ADJUDICATION_REGISTRY 并通过 import 期 _assert_registry_consistency 校验

## 2. 超时催办

- [ ] 2.1 core/admin_monitor.py：信号摄取/直发唤起路径（5676-5714 区域）挂超时附载——扫描未 handled 且龄期>24h 的升级/信号类告警，注入摘要与 choices_for 结果（单次附载上限 5 条）；72h 未 handled 在告警存储更新处升 severity 一档并带已升档标记防重复
- [ ] 2.2 core/self_review.py：将 _unhandled_escalation_aging 龄期盘点导出为催办数据源复用（不改变自省摘要行为）

## 3. 测试

- [ ] 3.1 tests/test_adjudication_choice_coverage_stale_nudge.py：覆盖 registered_signal_types/choices_for 两类新信号、24h 附载与条数上限、72h 升档恰一次、既有 15 类注册一致性与 admin_auto_exec 档位不回归