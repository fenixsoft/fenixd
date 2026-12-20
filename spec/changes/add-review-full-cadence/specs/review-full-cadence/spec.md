## ADDED Requirements

### Requirement: 全仓兜底周期配置

`admin.code_review.full_every_days` SHALL 由 `ConfigLoader.get_code_review_config` 读取并随段返回 `full_every_days` 键：取值为正整数天数或 `0`（关闭），缺省 `7`；非整数、负数或非数字回退缺省并沿既有配置告警通道留痕，MUST NOT 阻断评审主链。`.fenix/config.template.yaml` 的 `admin.code_review` 段 MUST 以注释形态列出该键（缺省、`0` 关闭、仅 `scope=window` 时生效）。Dashboard 设置页代码质量卡 MUST 提供「全仓兜底周期（天）」数字框，`scope` 为 `window` 时可编辑、为 `full` 时禁用并注明不适用；`config_admin` 缺省 / 合并 / 校验三处登记（非正整数且非 0 拒绝）。

#### Scenario: 非法值回退缺省

- **WHEN** 配置写入 `full_every_days: weekly`
- **THEN** 读取器回退 `7` 并留一条配置告警，评审链不受阻

#### Scenario: 零值关闭

- **WHEN** 配置写入 `full_every_days: 0` 且 `scope: window`
- **THEN** 周期审查永不改跑全仓档（只信 manual_full）

#### Scenario: 设置页写入与回显

- **WHEN** 用户把数字框改为 3 并保存
- **THEN** 回读配置得到 3，刷新后数字框回显 3；切 `scope` 为 `full` 时数字框禁用

### Requirement: 到期改跑全仓档

周期审查检查点 SHALL 在 `scope=window` 时判定到期：`last_full_run_at` 缺失，或（本地日历日 − `last_full_run_at` 日）≥ `full_every_days` 天。到期时本次 scheduled 审查 MUST 以全仓档派发（`review_kind=scheduled`、`window_start=None`、manifest 为全仓受控文件），沿用全仓档既有行为（快照核销资格、覆盖缺口降格与锚、早退即时接管）；日志 MUST 标注 `full_cadence_due=true` 与距上次全仓天数。未到期时按 window 档既有口径派发，行为逐字节不变。`scope=full` 时不做判定。同日防重闸、`run_at` 时点门、夜间静默窗与单飞闸 MUST 照常生效。

#### Scenario: 水位缺失首次即全仓

- **WHEN** `scope=window`、`full_every_days=7`、`code_review_state.json` 无 `last_full_run_at`
- **THEN** 下一次 scheduled 审查以全仓档派发，日志含 `full_cadence_due=true`

#### Scenario: 未到期按窗口派发

- **WHEN** `last_full_run_at` 为 2 天前、`full_every_days=7`
- **THEN** 周期审查按 window 档派发，日志无 `full_cadence_due`

#### Scenario: 到期派发沿用全仓档兜底

- **WHEN** 到期改跑的全仓档 run 早退
- **THEN** 既有的早退判定与同迭代即时接管照常触发（与普通全仓档 run 无差别）

### Requirement: 全仓覆盖完整水位

`.fenix/code_review_state.json` SHALL 新增 `last_full_run_at`（ISO 时刻）。该水位 MUST 只在全仓档 run **覆盖完整收尾**时写入：`manual_full` 成功收尾、scheduled 全仓档收尾覆盖缺口 ≤ 阈值，或其续审链达累计覆盖完整（快照核销解锁的同一判定点）。覆盖不完整（partial / 锁定 / error）MUST NOT 写水位。写水位 MUST 与既有 `last_run_date` / `last_run_at` 写入同文件、同原子写口径，MUST NOT 复位既有字段。

#### Scenario: 全仓完整收尾写水位

- **WHEN** 到期改跑的全仓档 run 覆盖 423/423 收尾
- **THEN** `last_full_run_at` 为该 run 收尾时刻；下一次周期审查按 window 派发

#### Scenario: 早退续审补齐后写水位

- **WHEN** 全仓档主 run 早退只覆盖 150/423，续审链补齐到 423/423
- **THEN** 续审 run 收尾时写 `last_full_run_at`

#### Scenario: 覆盖不完整不写水位

- **WHEN** 全仓档 run 收尾覆盖缺口仍超阈值且续审未收敛（锚升级）
- **THEN** `last_full_run_at` 不变，下一周期继续判到期

#### Scenario: manual_full 成功重置周期

- **WHEN** 用户在项目页手动触发全库审查并成功收尾
- **THEN** `last_full_run_at` 更新，兜底周期自此重新起算
