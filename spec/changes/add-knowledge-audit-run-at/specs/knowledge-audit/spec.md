## ADDED Requirements

### Requirement: 审计触发时点

每日知识审计 SHALL 受触发时点门控：配置键 `knowledge.audit_run_at`（本地时间 HH:MM）由 `ConfigLoader.get_knowledge_lane_config` 读取并随段返回 `audit_run_at`，缺省 `04:00`；非字符串或格式非法回退缺省并沿既有配置告警通道留痕。`knowledge_daily_check` 执行体检段 SHALL 同时满足「自然日防重未落日戳」与「本地当前时刻 ≥ 生效时点」；未到时点 MUST 静默跳过且不落日戳（到点后的第一个检查点执行），到点后沿既有口径执行并落日戳。仲裁清单消费段 MUST 保持每检查点独立执行，不受时点门影响。`.fenix/config.template.yaml` 的 `knowledge` 段 MUST 以注释形态列出该键与缺省。

#### Scenario: 午夜后未到点不跑

- **WHEN** 00:01 检查点、`audit_run_at` 缺省 04:00、当日未落日戳
- **THEN** 体检段跳过、不落日戳、不留错误日志；仲裁消费段照常执行

#### Scenario: 到点后首个检查点执行

- **WHEN** 04:02 检查点、当日未落日戳
- **THEN** 体检段执行并在成功后落日戳；同日 04:07 检查点因日戳不再执行

#### Scenario: 显式时点生效

- **WHEN** 配置 `audit_run_at: "01:30"`
- **THEN** 01:30 后的第一个检查点执行体检

#### Scenario: 非法值回退缺省

- **WHEN** 配置 `audit_run_at: "4am"`
- **THEN** 生效时点为 04:00 并留一条配置告警，检查点不中断

#### Scenario: 开关关闭零动作

- **WHEN** `audit_enabled` 为 false
- **THEN** 时点门不参与判定，体检段零动作（既有行为不变）
