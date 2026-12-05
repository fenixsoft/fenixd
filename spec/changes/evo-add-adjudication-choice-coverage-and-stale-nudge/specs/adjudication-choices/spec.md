# 能力规格：adjudication-choices —— 升级告警裁决覆盖与超时催办

## ADDED Requirements

### Requirement: env_fix_receipt_unverified 裁决选项组

系统 MUST 在 `core/dashboard/data/adjudication_choices.py` 的 `_ADJUDICATION_REGISTRY` 为 `env_fix_receipt_unverified`（kind=ESCALATION，记录带 spec）登记两个 spec 作用域选项：

- `env_fix_confirm_resolved`：action `ignore`，spec_scoped=True，destructive=False，risk_tier=state-advance——仅关告警、不改 spec 状态；
- `env_fix_reenv_reverify`：action `reset_verification`，spec_scoped=True，destructive=False，risk_tier=state-advance——复用既有执行器，仅对冻结/blocked 宿主 spec 放行，终态 spec 返回 ok=False 且告警保持未处理。

新选项 id 不得与存量跨桶冲突；同 id 跨桶 action/spec_scoped/destructive/requires_payload/risk_tier 五元语义 MUST 一致（import 期 `_assert_registry_consistency` fail-fast）。`VERIFY_CHAIN_SIGNAL_TYPES` MUST 收录 `env_fix_receipt_unverified`，否则 `reset_verification` 显式 signal_type 分支拒绝该动作。

#### Scenario: 注册与查询

- **WHEN** import `core.dashboard.data.adjudication_choices`
- **THEN** `registered_signal_types()` 含 `env_fix_receipt_unverified`，`choices_for("env_fix_receipt_unverified")` 返回上述两项，`_assert_registry_consistency()` 通过

#### Scenario: 终态宿主 spec 可一键收口

- **WHEN** 对宿主 spec 已终态（done/pushed）的 env_fix_receipt_unverified 告警选择 `env_fix_confirm_resolved`
- **THEN** action `ignore` 执行成功、告警被标记 handled，spec 状态不变

#### Scenario: 非冻结/blocked 状态的拒绝

- **WHEN** 对未处于冻结/blocked 的宿主 spec 选择 `env_fix_reenv_reverify`
- **THEN** 执行器返回 ok=False 与原因，告警保持未处理

### Requirement: verify_regression_missing 全局选项组与执行器

系统 MUST 为 `verify_regression_missing`（kind=SIGNAL，spec=None，不入告警区）登记全局（spec_scoped=False）三选，risk_tier=state-advance：

- `disable_regression_lane`：action `disable_regression_lane`——写项目 `.fenix/regression_lane.json` mode=disabled，后续不再发该信号，回归守卫 fail-closed 语义不变；
- `draft_minimal_regression`：action `draft_minimal_regression`——按 evidence「项目名=」匹配、取 created 最新一条未 handled 的 verify_regression_missing 记录清 escalated 标记（MUST NOT 批量清历史记录），下一轮摄取重投 Administrator 走既有补段流程；
- `waive_regression_missing`：action `waive_regression_missing`——写同一 marker mode=waived，回归契约守卫视同 regression 段已满足。

三个 action MUST 在 `execute_adjudication_choice` 有执行器映射；执行失败返回 ok=False 且告警保持未处理。`code_fix` 回归契约守卫 MUST 在发信号前读取 marker，文件缺失/损坏 fail-open 按原行为。`SIGNAL_CHANNEL_SIGNAL_TYPES` MUST 收录 `verify_regression_missing`（SIGNAL 记录的选项由 Administrator 契约消费）；`disable_regression_lane` / `waive_regression_missing` MUST 列入 `ADMIN_CHAIN_EXCLUDED_CHOICE_IDS`（项目级持久静默属人类拍板面），链上 Admin 仅可选 `draft_minimal_regression`。选项 desc MUST 注明「根治件落地后摘除」的过渡 shim 让位关系。

#### Scenario: 停用提醒车道后不再发信号

- **WHEN** 选择 `disable_regression_lane`
- **THEN** `.fenix/regression_lane.json` 写入 mode=disabled，后续 code-fix 守卫不再发射 verify_regression_missing，告警被标记 handled，批次 fail-closed 行为不变

#### Scenario: 补段重投

- **WHEN** 选择 `draft_minimal_regression`
- **THEN** 原信号记录 escalated 标记被清除，下一轮摄取重投 Administrator 走既有 SIGNAL_RECOMMENDATION 补段流程

#### Scenario: 豁免生效

- **WHEN** 选择 `waive_regression_missing`
- **THEN** marker mode=waived 写入，后续守卫不再阻断批次、不再发信号

#### Scenario: 未配置 marker 的既有行为不回归

- **WHEN** 项目无 `.fenix/regression_lane.json`
- **THEN** code-fix 回归契约守卫行为与引入本机制前逐字一致

#### Scenario: 链上拍板面收敛

- **WHEN** 查询 `choices_for_admin_chain("verify_regression_missing")`
- **THEN** 仅返回 `draft_minimal_regression`，`disable_regression_lane` 与 `waive_regression_missing` 被人类专属排除集滤除

### Requirement: 24 小时超龄附载

admin_monitor 的唤起单点 `_invoke_administrator` MUST 在派发前附载未 handled 且龄期≥24h 的升级/信号类告警摘要及其 `choices_for` 选项：

- 扫描源为 `AdminStore.read_all()`，kind∈(escalation, signal)，过滤 `handled=True`；
- 龄期按 `created` 计算，created 缺失/不可解析跳过；
- 单次最多 5 条（按龄期降序），单条摘要截断防 prompt 撑爆；
- 未注册信号只附摘要（choices 为空）；
- 附载写入 signal 的拷贝（evidence/description），MUST NOT 就地改写调用方 dict，MUST NOT 覆盖既有 chain_choices 键；
- escalation_chain 链派发（直调 `run_administrator`）不在本附载范围（非目标）。

#### Scenario: 24h+ 告警随下一次唤起附载

- **WHEN** 存在一条 24h+ 未 handled 的 escalation 或 signal 告警，并发生一次 admin_monitor 唤起
- **THEN** 该告警摘要与 choices 出现在本次 prompt 输入中，且调用方 signal dict 未被原地修改

#### Scenario: 条数上限

- **WHEN** 存在 6 条 24h+ 未 handled 告警
- **THEN** 本次附载至多 5 条，按龄期降序取前 5

#### Scenario: 不满足龄期不附载

- **WHEN** 所有未 handled 告警龄期均 <24h 或已 handled
- **THEN** 附载为空，prompt 与引入本机制前一致

### Requirement: 72 小时 severity 升档

系统 MUST 在 admin_monitor 的周期巡检中对龄期≥72h 且未 handled 的 major 告警升为 critical，且恰好一次：

- 通过 `AdminStore.update_records` 原地改写，写入 `stale_severity_bumped_at` 标记；
- 仅对 major 生效；critical 不变；warning/minor/info 不动（避免被意外推入 HUMAN_SEVERITIES 人工队列）；
- 已带标记的记录不重复升档。

#### Scenario: 72h major 升 critical 一次

- **WHEN** 一条未 handled major 告警龄期达到 72h，巡检执行两次
- **THEN** 第一次升为 critical 并写 marker，第二次不再改动 severity

#### Scenario: critical 与低档位不升

- **WHEN** 一条未 handled critical（或 warning/minor）告警龄期达到 72h
- **THEN** severity 保持不变，不写升档 marker

### Requirement: 自省摘要行为不变

`_unhandled_escalation_aging` 与每日自省摘要的渲染口径 MUST 保持不变；导出的常量/助手仅作为口径单源供 monitor 引用，MUST NOT 改变既有输出。

#### Scenario: 自省输出不回归

- **WHEN** 每日自省渲染
- **THEN** 未处理升级计数/明细/龄期注记与引入本机制前逐字一致

## 验收

- `registered_signal_types()` 含两类新信号，`choices_for` 返回对应选项组，import 期一致性校验通过。
- 五个选项动作在 `execute_adjudication_choice` 可执行（env 两项复用既有动词，verify 三项新增执行器）；`VERIFY_CHAIN_SIGNAL_TYPES` 含 `env_fix_receipt_unverified`；`choices_for_admin_chain("verify_regression_missing")` 仅剩 `draft_minimal_regression`。
- `.fenix/regression_lane.json` 缺失时既有 code-fix 行为不回归；disabled/waived 两种 mode 各自生效。
- 24h 附载与 5 条上限、72h 升档恰一次、critical/低档位不升档均有测试。
- 既有 17 类信号注册一致性与 admin_auto_exec 档位行为不回归；`tests/test_adjudication_choices.py` 的 17 类计数、非作用域 action 集、`SIGNAL_CHANNEL_SIGNAL_TYPES` 断言同步更新。
