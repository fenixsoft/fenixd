## Deliverables

```yaml
- path: core/dashboard/data/adjudication_choices.py
  kind: modify
- path: core/dashboard/data/admin_actions.py
  kind: modify
- path: core/admin_monitor.py
  kind: modify
- path: core/code_fix.py
  kind: modify
- path: core/self_review.py
  kind: modify
- path: tests/test_adjudication_choice_coverage_stale_nudge.py
  kind: new
- path: tests/test_adjudication_choices.py
  kind: modify
- path: core/pm_engine/family.py
  kind: reference
- path: core/pm_engine/escalation_chain.py
  kind: reference
- path: core/admin_auto_exec.py
  kind: reference
- path: core/admin_store.py
  kind: reference
- path: core/dashboard/data/admin_alerts.py
  kind: reference
- path: core/agent_runner/prompt_builder.py
  kind: reference
```

## 1. 注册表扩两类与可执行动作

- [ ] 1.1 core/dashboard/data/adjudication_choices.py：新增 env_fix_receipt_unverified 选项组（`env_fix_confirm_resolved` action=ignore / `env_fix_reenv_reverify` action=reset_verification，均 spec_scoped=True，risk_tier=state-advance）与 verify_regression_missing 全局选项组（`disable_regression_lane` / `draft_minimal_regression` / `waive_regression_missing`，spec_scoped=False，action 与 id 同名，risk_tier=state-advance，desc 注明过渡 shim 让位关系），汇入 `_ADJUDICATION_REGISTRY` 并通过 import 期 `_assert_registry_consistency` 校验；`SIGNAL_CHANNEL_SIGNAL_TYPES` 补 verify_regression_missing；`ADMIN_CHAIN_EXCLUDED_CHOICE_IDS` 补 disable/waive 两项（人类拍板面专属）
- [ ] 1.2 core/dashboard/data/admin_actions.py：`VERIFY_CHAIN_SIGNAL_TYPES` 补 `env_fix_receipt_unverified`（否则 reset_verification 显式 signal_type 分支拒绝）；`execute_adjudication_choice` 新增三个非作用域执行器——`disable_regression_lane`（写 `.fenix/regression_lane.json` mode=disabled）、`draft_minimal_regression`（清目标记录 escalated 标记重投补段）、`waive_regression_missing`（写 mode=waived）；失败返回 ok=False 且不误关告警
- [ ] 1.3 core/code_fix.py：回归契约守卫（`contract.regression is None` 分支）发 verify_regression_missing 前读取 `.fenix/regression_lane.json`——disabled 跳过发射、waived 视同 regression 段已满足；文件缺失/损坏 fail-open 保持原行为

## 2. 超时催办

- [ ] 2.1 core/admin_monitor.py：在 `_invoke_administrator` 挂 24h 附载——对 signal 拷贝扫描 `store.read_all()` 中 kind∈(ESCALATION, SIGNAL)、未 handled、龄期≥24h 的告警（按龄期降序取至多 5 条），注入摘要与 `choices_for` 结果并截断单条长度；不就地改写调用方 dict，不覆盖 chain_choices
- [ ] 2.2 core/admin_monitor.py：`run_once` 周期巡检段对龄期≥72h、未 handled、severity=major 的记录经 `store.update_records` 升为 critical 并写 `stale_severity_bumped_at` 防重复；critical 与 warning/minor/info 不动
- [ ] 2.3 core/self_review.py：将 `UNHANDLED_ESCALATION_AGING_HOURS` 与 `_unhandled_escalation_aging` 导出/加 kind 参数供催办复用（SIGNAL 类由 monitor 侧扫描补足），不改变自省摘要渲染行为

## 3. 测试

- [ ] 3.1 tests/test_adjudication_choice_coverage_stale_nudge.py：覆盖 `registered_signal_types`/`choices_for` 两类新信号、三个新 action 执行器成功与失败路径、marker 缺失时 code-fix 既有行为不回归、24h 附载与 5 条上限、72h 升档恰一次与 critical/低档位不升、既有 17 类注册一致性与 admin_auto_exec 档位不回归
- [ ] 3.2 tests/test_adjudication_choices.py：同步既有硬断言——`_EXPECTED_CHOICE_IDS` 增两桶、`test_covers_exactly_17_signal_types` 改 19、非作用域 action 集增三个新动词、`SIGNAL_CHANNEL_SIGNAL_TYPES` 期望增 `verify_regression_missing`、发射点接线测试的排除集改用 `SIGNAL_CHANNEL_SIGNAL_TYPES`（否则新增 SIGNAL 通道信号会被误断言为 ESCALATION）、链上拍板面断言补 `choices_for_admin_chain("verify_regression_missing") == {draft_minimal_regression}`；tests/test_admin_direct_exclusive_choice_guard.py 的「7 项人类专属」注释同步改 9（集合迭代逻辑本身无需改）

## 4. 存量消化

- [ ] 4.1 机制落地后人工消化 fenixd-website 存量 4 条（4d9d041fd54c 宿主已终态 done 径直 `env_fix_confirm_resolved`；其余按新选项逐条裁决），操作留痕进处置记录
