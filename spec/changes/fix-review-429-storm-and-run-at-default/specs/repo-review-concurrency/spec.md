## ADDED Requirements

### Requirement: 风暴收场按覆盖缺口续审

带 `[review_429_storm=true]` 止损标记收场的全仓档审查 run（`review_kind=manual_full` 或 `window_start=None` 的 scheduled run）SHALL 按覆盖缺口处理而非成功：计划缺批（未派发批次）与实际覆盖差额触发既有覆盖缺口降格（partial、`code_review_coverage_gap` 告警、pending-writeoff 锚 reason=coverage_gap），锚 payload `gap_kind` MUST 为 `review_429_storm`（沿既有收场归类命名）（MUST NOT 判早退、MUST NOT 触发同迭代即时接管——刚遇风暴，等一个巡检周期是自然退避）。续审由既有巡检 tick 通道派发，`redispatch_of` 指回该 run，并发按跨 run 429 记忆折减为 1（既有机制）；`last_full_run_at` 只在续审链达累计覆盖完整后推进（既有 full-cadence 规则）。收尾对账 MUST 留痕主产物行数与分片行数之比（自审占比），供判断是否出现"行齐而深度空"。window 档（`window_start` 非 None）风暴收场 MUST NOT 写缺口锚、MUST NOT 走 partial 降格（既有降格分支仅全仓档可达）；其可见性由既有 `review_429_storm` 管理员告警承担（两档均落），未审文件由下一轮全仓兜底（`full_every_days`）与文件再变更入窗重覆盖。

#### Scenario: 止损收场判缺口不判成功

- **WHEN** 某 full 档 run 带 `review_429_storm=true; failed_shards=3` 收场，覆盖 150/423
- **THEN** run 终态 partial、告警落账、锚在册且 `gap_kind=review_429_storm`；worker 不做即时接管
- **AND** 下一巡检 tick 派发续审，`redispatch_of` 指回该 run，续审并发为 1

#### Scenario: 水位在续审补齐后才推进

- **WHEN** 上述续审链补齐到 423/423
- **THEN** `last_full_run_at` 在续审收尾写入；补齐前不写入

#### Scenario: 自审占比留痕

- **WHEN** 止损收场时主产物 25 行、分片 120 行
- **THEN** 收尾日志含 `self_reviewed_rows=25 shard_rows=120` 形态的留痕

#### Scenario: window 档风暴收场不降格不写锚

- **WHEN** 某 window 档（`window_start` 非 None）run 带止损标记收场
- **THEN** 不写 coverage_gap 锚、不走 partial 降格；`review_429_storm` 管理员告警照落，且不判早退
