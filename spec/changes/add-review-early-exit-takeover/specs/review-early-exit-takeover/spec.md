## ADDED Requirements

### Requirement: 早退机械判定

全仓审查 run 收尾对账 SHALL 在既有「计划缺批」判定基础上识别**早退**：批次计划存在至少一个零结果行的批，且 run 以执行成功终态结束（非 error、非超时、非排水终止、非 429 止损标记）。判定 MUST 是纯机械条件，不读 agent 回复文本。命中时：

- `CodeReviewResult` MUST 带 `early_exit=True` 与 `undispatched_batches`（批号列表，按计划顺序）；
- 覆盖缺口锚 payload MUST 带 `gap_kind="early_exit"` 与 `undispatched_batches`；非早退缺口（429 / 超时 / 排水 / error 收场）`gap_kind` 取既有原因或 `other`；
- run_metrics 行 MUST 带 `early_exit=true` 与 `undispatched_batches=<n>`；
- 既有覆盖缺口降格（partial、告警、锚、attempts）MUST 照常执行，早退判定不改变终态判定，只追加分类。

#### Scenario: 分片未齐即收工判为早退

- **WHEN** 某 scheduled 全仓 run 执行终态为 success，批次计划含 b1–b22，分片 + 主产物只覆盖 b1–b6（b7 部分落盘）
- **THEN** `CodeReviewResult.early_exit` 为 True，`undispatched_batches` 为 `["b8", …, "b22"]`
- **AND** 锚 payload `gap_kind` 为 `early_exit`，run 终态仍按覆盖缺口降格为 partial

#### Scenario: 429 风暴收场不判早退

- **WHEN** 某 run 带 `[review_429_storm=true; failed_shards=3]` 止损标记收场，且计划缺批
- **THEN** `early_exit` 为 False，锚 `gap_kind` 不为 `early_exit`

#### Scenario: error 收场不判早退

- **WHEN** 某 run 以 error 终态收场且计划缺批
- **THEN** `early_exit` 为 False

### Requirement: 同迭代即时接管

执行 scheduled 全仓审查的 worker SHALL 在 `run_code_review` 返回且结果带 `early_exit=True` 时，于**同一 worker 迭代内**立即执行锚消费与续审派发：复用既有锚分支（剃余 manifest、`attempts` 上限、单飞闸、夜窗顺延、429 归因拒绝），不等待下一个巡检 tick。即时派发被任一守卫拒绝时 MUST 回退既有 tick 通道（锚保持在册），MUST NOT 丢锚、MUST NOT 重复派发（同锚至多一次成功派发，`_claim_writeoff_resume_dispatch` 认领语义不变）。接管时延（主 run 收尾时刻 → 续审派发时刻）MUST ≤ 60 秒（守卫全放行时）；派发日志与锚消费留痕 MUST 标注 `takeover=early_exit` 与 `takeover_latency_s`。即时接管以覆盖缺口锚在册为前提：早退但覆盖缺口未超既有降格阈值（收尾未落锚）时，锚消费沿既有分支空转、本轮无续审派发（残留文件由下一个 scheduled 全仓 run 自然覆盖），`early_exit` 分类与连续早退计数照常生效；MUST NOT 为触发即时接管绕过既有阈值另写锚。

#### Scenario: 早退后同迭代派发续审

- **WHEN** 主 run 17:23:47Z 以早退收尾，锚 reason=coverage_gap、gap_kind=early_exit，守卫全部放行
- **THEN** 续审 run 在 17:24:47Z 前派发，manifest `redispatch_of` 指回主 run
- **AND** 日志含 `takeover=early_exit` 与 `takeover_latency_s`

#### Scenario: 夜窗内回退 tick 通道

- **WHEN** 早退发生在夜间静默窗内，即时派发被夜窗守卫拒绝
- **THEN** 锚保持在册，窗口结束后由既有巡检 tick 通道派发；不重复派发

#### Scenario: 非早退缺口不触发即时接管

- **WHEN** 某 run 因 429 风暴收场留下锚（gap_kind 非 early_exit）
- **THEN** worker 不做即时接管，沿既有 tick 通道处理

### Requirement: 批次计划接管

即时接管派发续审前，框架 SHALL 按主 run 的 `.fenix/code-review/plan-<主 run_id>.json` 预写续审 run 的 `plan-<续审 run_id>.json`：内容为「计划缺批」各批（批号与主 run 一致）且文件取该批文件 ∩ 剩余 manifest；剩余文件中不属于任何缺批的，追加为尾批 `b<N+1>`（N 为缺批最大批号）。预写 MUST 原子写（临时文件 + rename）；主 run 计划缺失 / 损坏时不预写（续审自行规划，沿既有口径），并留痕。续审 run 的 run jsonl 重派注记 MUST 带 `takeover_plan_path`，prompt 经 `{takeover_plan_path}` 占位符注入该路径（无接管时占位符为空串且条款不渲染）。

#### Scenario: 预写计划只含未派发批

- **WHEN** 主 run 计划 b1–b22、缺批 b8–b22，剩余 manifest 273 个文件，其中 5 个不属于任何缺批
- **THEN** 续审计划含 b8–b22（文件为各批 ∩ 剩余）与尾批 b23（5 个文件）
- **AND** 续审 prompt 含 `takeover_plan_path` 指向该文件

#### Scenario: 主 run 计划损坏不预写

- **WHEN** 主 run 计划文件不可解析
- **THEN** 不预写续审计划，日志留痕「无计划可接管」，续审沿既有自行规划口径

### Requirement: 连续早退信号

同一项目连续 2 个 scheduled 全仓 run 判为早退时，SHALL 落一条 `code_review_early_exit` 信号（severity=info，evidence 含两个 run id 与各自缺批数），同日去重；早退链被一次非早退 scheduled run 打断后计数清零。该信号 MUST NOT 触发重派（重派由即时接管 / tick 通道负责），只用于把该失效面从通用覆盖缺口中单独指出来。

#### Scenario: 连续两夜早退落信号

- **WHEN** 12-19 与 12-20 的 scheduled run 均判早退
- **THEN** 12-20 收尾落一条 `code_review_early_exit` 信号，evidence 含两个 run id

#### Scenario: 单次早退不落信号

- **WHEN** 仅一个 scheduled run 早退，前一夜 run 覆盖完整
- **THEN** 不落 `code_review_early_exit` 信号，计数为 1
