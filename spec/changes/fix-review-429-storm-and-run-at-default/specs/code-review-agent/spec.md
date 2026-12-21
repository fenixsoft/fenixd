## MODIFIED Requirements

### Requirement: 周期窗口与自省同源

需求题名沿用基线（add-code-review-agent-and-quality-tab 立项、add-code-review-scope-config 改写、add-code-review-run-at 收窄为「缺省回退自省」）。本变更把缺省回退改为「自省时点错开 30 分钟」：触发时点与窗口水位均可独立于自省，未显式配置 / 无自身水位时回退自省，但触发时点缺省 MUST 晚于自省 30 分钟，避免午夜三车道同抢网关（429 为账户级限流）。scope 双档（window/full）与既有调度守卫全部保留。

- 触发时点 MUST 读独立配置键 `admin.code_review.run_at`（本地时间 HH:MM）；该键缺失或非法时 MUST 回退「`admin.self_review.run_at` 生效值（含其缺省）+ 30 分钟」，跨日回绕（如 23:45 → 00:15）；回退解析由 `ConfigLoader.get_code_review_config` 单源完成，检查点 MUST NOT 二次解析。显式配置的 `run_at` 照旧原样生效。
- `admin.code_review.scope` 取值 `window` | `full` 不变；非法值（含缺失/类型错误）MUST 回退 `window`。
- scope=`window`（缺省）：审查窗口水位 MUST 由审查车道自身承载——调度收尾将本轮审查完成时刻写入 `.fenix/code_review_state.json` 的 `last_run_at`；`compute_window` 计算 `window_start` MUST 优先读该字段，字段缺失（首跑/存量状态）MUST 回退读 `.fenix/self_review_state.json` 的 `last_run_at`，再缺失回退 `now - 24h`。`window_kind` 映射不变。窗口内审查对象定义不变：`window_start` 之后合并/产出到主树的 SPEC 所变更的文件集合。
- scope=`full`：审查对象 MUST 为全仓受控源码文件，`window_start` 以 None 参与 run；`max_files` 上限 MUST 同样生效；触发时点同读独立键。
- 调度守卫 MUST 与自省一致：同一自然日不重复触发；未到生效 `run_at` 不触发；单飞判定不变；`admin.code_review.enabled` 为 false 时全链路零动作；`review_kind` 保持 `scheduled`。
- 巡检循环中 code-review 检查点 MUST 仍先于自省检查点执行（自省收尾覆写自身 `last_run_at` 的既有约束，与触发时点解耦正交）。

#### Scenario: 独立时点生效且互不连带

- **WHEN** `admin.code_review.run_at` 配置为 "13:00"、`admin.self_review.run_at` 为 "01:00"
- **THEN** 自省检查点 01:00 照常触发；code-review 检查点在 01:00 巡检轮返回 `reason=before_run_at` 不派发；13:00 后巡检轮 code-review 正常派发且不触发自省

#### Scenario: 缺省错开自省 30 分钟

- **WHEN** 配置中不存在 `admin.code_review.run_at` 键，`admin.self_review.run_at` 为 "00:00"
- **THEN** 生效触发时点为 "00:30"；00:00 巡检轮返回 `reason=before_run_at`

#### Scenario: 缺省跨日回绕

- **WHEN** `admin.code_review.run_at` 缺失，`admin.self_review.run_at` 为 "23:45"
- **THEN** 生效触发时点为 "00:15"（次日），同日防重闸口径不变

#### Scenario: 非法值回退

- **WHEN** `admin.code_review.run_at` 为 "abc"、`123`、"25:00" 等非法值
- **THEN** 回退「自省生效值 + 30 分钟」并留痕，巡检路径不因脏值中断（对齐 scope 回退口径）

#### Scenario: 窗口水位优先审查自身

- **WHEN** code-review 以独立时点 13:00 完成过至少一轮（state 含 `last_run_at`），自省 01:00 已覆写自身 `last_run_at`
- **THEN** 下一轮窗口 `window_start` 取 code-review 自身 `last_run_at`，两轮审查之间的全部变更被覆盖

#### Scenario: scope=full 在独立时点下照常收全仓

- **WHEN** `admin.code_review.scope` 为 `full` 且 `admin.code_review.run_at` 为 "13:00"
- **THEN** 13:00 后巡检轮按 `collect_manifest(scope="full")` 收集全仓并经 `max_files` 截断，`window_start=None`、`review_kind="scheduled"`

## ADDED Requirements

### Requirement: 429 风暴止损不自审

`agents/code-review.md`「429 处置」的止损线 SHALL 改为「停派不自审」：连续 3 个及以上子代理在派发后 60 秒内死于 429 时，MUST 立即停止派发子代理、等待并收齐在飞分片（已落盘分片不再重审），**MUST NOT 由编排者自审剩余文件**，按既有落盘纪律收尾并在统计行末追加 `[review_429_storm=true; failed_shards=<n>]`；剩余批次由框架按「计划缺批」接管续审。等待期间 MUST NOT 以等待为由结束回合（既有「等待与收集」条款的轮询分片与不结束回合要求不变，其中「亲自审查 / 继续自审未派发文件」的自审指令自止损触发起 MUST NOT 再适用）。框架侧收尾对账 MUST 把带止损标记的 run 的 `gap_kind` 记为 `review_429_storm`（不判早退），并留痕主产物行数 / 分片行数之比（自审占比）。

#### Scenario: 止损后不自审

- **WHEN** 某 run 派出 3 批后连续 3 个子代理 60 秒内死于 429
- **THEN** 编排者停止派发、收齐在飞分片后收尾，统计行带 `[review_429_storm=true; failed_shards=3]`
- **AND** 主产物只含编排者在止损前已审的文件行，剩余批次的文件不落行

#### Scenario: 提示词契约同步

- **WHEN** 渲染 code-review 提示词
- **THEN** 「429 处置」段含「MUST NOT 自审」语义的条款（措辞沿既有允许 / 不允许风格），不再含「转为自己逐文件审查剩余文件」，且含止损后等待与收集期不自审的边界句

#### Scenario: 窗口水位回退现状

- **WHEN** `code_review_state.json` 无 `last_run_at`（存量状态或首跑）
- **THEN** `window_start` 取自省 `last_run_at`（再缺失回退 `now - 24h`），与现状路径逐位一致

#### Scenario: 非法 scope 回退窗口模式

- **WHEN** `admin.code_review.scope` 为 `"today"`（非法值）
- **THEN** 周期触发 MUST 按 scope=`window` 执行（触发时点与水位按本需求条款），MUST NOT 报错中断巡检

#### Scenario: 开关关闭零动作

- **WHEN** `admin.code_review.enabled` 为 false（任意 scope 与 `run_at` 取值）
- **THEN** 到达生效时点 MUST NOT 派发 code-review run、MUST NOT 写任何 code-review 产物
