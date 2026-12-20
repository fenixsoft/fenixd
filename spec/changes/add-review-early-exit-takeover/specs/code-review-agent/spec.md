## ADDED Requirements

### Requirement: 续审接管条款

`agents/code-review.md` SHALL 含「续审接管」条件段，由占位符 `{takeover_plan_path}` 驱动：非空时渲染以下条款，为空时整段不渲染（prompt 与无接管时逐字节一致）：

- 本 run 的批次计划已由框架按上一 run 的未派发批写定于 `{takeover_plan_path}`，MUST 直接按该计划派发，MUST NOT 重写、MUST NOT 追加或合并批次；
- 上一 run 在分片未派完时结束了回合，本 run 的全部子代理 MUST 同步派发（`run_in_background: false`），派发后轮询分片直到聚合行数覆盖 manifest，MUST NOT 在分片未齐时结束回合；
- 本 run 若再次在分片未齐时结束回合，框架会再次接管，但会计入连续早退信号。

该段 MUST 位于「分批与并行」之后、「落盘纪律」之前，措辞沿既有条款风格（允许 / 不允许），不含禁用词。

#### Scenario: 接管 prompt 渲染条款

- **WHEN** 框架以 `takeover_plan_path=.fenix/code-review/plan-code-review-<ts>.json` 派发续审
- **THEN** prompt 含「续审接管」段与该路径，含「同步派发」与「不得重写计划」条款

#### Scenario: 无接管时不渲染

- **WHEN** 普通 scheduled 全仓 run 派发（`takeover_plan_path` 为空）
- **THEN** prompt 不含「续审接管」段，与改动前逐字节一致
