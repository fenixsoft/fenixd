# 全仓审查早退机械判定与同迭代即时接管

<!-- knowledge: capability=review-early-exit-takeover rev=2
     sources=spec/changes/add-review-early-exit-takeover,spec/changes/fix-review-429-storm-and-run-at-default -->

全仓审查 run 分片未派完即收工（早退）的专门失效面：收尾对账以「计划缺批 ∧ 执行成功终态」纯机械条件判早退（`CodeReviewResult.early_exit` / `undispatched_batches`、锚 `gap_kind="early_exit"`、run_metrics 行 `early_exit=true`），worker 在 run 返回的同一迭代内即时消费覆盖缺口锚并派发续审（目标 ≤60 秒，守卫全放行时），续审接管主 run 已写定的未派发批次计划免于从零重规划；连续 2 个 scheduled 全仓 run 早退落 `code_review_early_exit` 提示级信号。早退此前被折叠进通用「覆盖缺口」与 429 风暴、超时、排水终止无法区分，续审要等下一个巡检 tick 且从零重写批次计划，12-19/12-20 连续两夜实测主 run 覆盖 150/423 收工、续审延迟约 5 分钟、22 分片重规划跑 82 分钟。

## 规则

- **早退判定（纯机械，不读回复文本）**：收尾对账处（`_reconcile_review_batch_plan` 返回 `plan_missing_batches` 之后）计算 `early_exit = bool(plan_missing_batches) and run_ok and not review_429_storm and not _checkpoint_flag_present`。执行成功终态取既有判定：`run_ok` 为 True（error / 超时 / 产物硬门拦截收场已折算 False）、无 429 止损标记 `[review_429_storm=true`、非排水旗标收场（`_checkpoint_flag_present`，单批收尾退出是框架指令而非 agent 主动收工）。判定只追加分类、不改变既有 success/partial 终态与降格判定；429 风暴标记解析相应前移到收尾对账之前（同一输入、判定结果不变）。命中时：`CodeReviewResult` 带 `early_exit=True` 与 `undispatched_batches`（批号列表按计划顺序）；覆盖缺口锚 payload 增 `gap_kind`（早退 `early_exit`、429 风暴 `review_429_storm`、其余 `other`）与 `undispatched_batches`；run_metrics 行带 `early_exit=true` 与 `undispatched_batches=<n>`（`_log_lane_run_metrics` 可选 `early_exit` dict 条件转发，不传时行不带该字段）。
- **同迭代即时接管**：scheduled 全仓 run 的 worker 在 `run_code_review` 返回且 `getattr(result, "early_exit", False)` 为 True 时，记录 `takeover_t0`（主 run 收尾时刻）并在 finally 复位单飞后同迭代调用共享锚消费入口 `_consume_writeoff_anchor(reason_hint="early_exit", takeover_t0=...)`，不等待下一个巡检 tick。派发成功时结构化续审日志追加 `takeover=early_exit` 与 `takeover_latency_s=<秒>`；接管时延（主 run 收尾 → 续审派发）目标 ≤60 秒。
- **守卫与回退（MUST NOT 丢锚、MUST NOT 重复派发）**：即时接管复用既有锚分支全链守卫——剃余 manifest（链累计覆盖）、锚上 attempts 上限（`_claim_writeoff_resume_dispatch` 认领，与 tick 通道同一入口）、单飞闸、夜窗顺延、429 归因拒绝（零产物升级标记复核，coverage_gap 锚豁免）。任一守卫拒绝即不派发、锚保持在册、留痕「即时接管被拒（原因），回退巡检通道」，由既有巡检 tick 的锚消费通道补位。接管以覆盖缺口锚在册为前提：早退但缺口未超既有降格阈值（收尾未落锚）时锚消费空转、本轮无续审派发（残留文件由下一个 scheduled run 自然覆盖），早退分类与连续早退计数照常，MUST NOT 为触发接管绕过阈值另写锚。
- **不递归接管**：接管派发的续审轮经 `takeover_on_early_exit=False` 关闭 worker 的早退接管分支，续审 run 自身再早退仍走既有 tick 通道与 attempts 上限；tick 扫描派发的续审轮同参数关闭（无递归链）。
- **批次计划接管**：接管派发前先申领续审 run id 并按主 run 计划预写 `write_takeover_plan(project_root, resume_run_id, origin_run_id, remaining_files)`：取主 run `plan-<origin_run_id>.json` 中零结果行的缺批（批号不变，文件取该批 ∩ 剩余 manifest，序随剩余清单），剩余文件中不属于任何缺批的（部分落盘批残余、主产物遗漏）追加尾批 `b<max+1>`，原子写 `plan-<resume_run_id>.json`；零结果行判据复用 `covered_files`（与收尾对账同读侧）。origin 计划缺失 / 损坏 / 形态非法返回 None，留痕「无计划可接管」不阻断派发（续审沿既有自行规划口径）。预写成功时 run jsonl 重派注记增 `takeover_plan_path`（绝对路径），prompt 经 `{takeover_plan_path}` 占位符条件渲染「续审接管」条款：计划已由框架写定、直接按计划派发、不得重写 / 追加 / 合并批次；全部子代理同步派发（`run_in_background: false`）并轮询分片到全覆盖；再次早退计入连续早退信号。占位符为空串时整段不渲染（prompt 与无接管形态逐字节一致，`_strip_code_review_takeover_section`）。
- **连续早退信号**：以 `code_review_state.json` 的 `last_scheduled_early_exit` 为源记录最近一个 scheduled 全仓非重派 run 的早退判定；连续 2 个为 True 时经 `AdminStore.append_if_absent` 落 `code_review_early_exit` 信号（severity=info，dedup_key 带本地自然日=同日去重，evidence 含两 run id 与各自缺批数）；一次非早退 scheduled run 打断即清零。信号只把失效面从通用覆盖缺口里单独指出来，MUST NOT 触发重派（重派由即时接管 / tick 通道负责）；signal_type 已登记 Dashboard 词表（`SIGNAL_TYPE_LABEL` + 双语 locale 键）。
- **与覆盖缺口 / tick 锚消费的分工**：覆盖缺口终态降格、告警、落锚、attempts 收口机制照旧（见 [review-coverage-gap-enforcement](review-coverage-gap-enforcement.md)），早退判定叠加其上只增分类；早退缺口由 worker 同迭代先行消费，其余缺口（429 / 超时 / 排水 / error 收场）维持既有巡检 tick 锚消费通道，非早退缺口行为不变。429 风暴止损收场的边界句（fix-review-429-storm-and-run-at-default）：止损标记收场恒不判早退（判定式中 `not review_429_storm` 排除项保持），其锚（`gap_kind=review_429_storm`）MUST NOT 被 worker 同迭代即时接管——刚遇账户级风暴，等一个巡检周期是自然退避；续审沿 tick 通道派发，并发按跨 run 429 记忆折减为 1，收场规则见 [repo-review-concurrency](repo-review-concurrency.md) 与 [review-coverage-gap-enforcement](review-coverage-gap-enforcement.md)。锚续审扫描（tick）保留为回退通道：即时派发被守卫拒绝、daemon 重启后恢复、非早退缺口三类场景照旧消费。

## 代码锚点

- 早退判定与锚分类、429 风暴标记前移：`core/agent_runner/maintenance_runs.py`（`run_code_review` 收尾对账段、`_maintain_coverage_gap_anchor` 的 `gap_kind` / `undispatched_batches` 形参、`_log_lane_run_metrics` 的 `early_exit` 转发）
- 结果信封字段：`core/agent_runner/result_gate.py`（`CodeReviewResult.early_exit` / `undispatched_batches`）；run_metrics 落键：`core/agent_runner/runner.py`（`_log_run_metrics` 的 `early_exit` 条件落键）
- 共享锚消费入口与即时接管：`core/admin_monitor.py`（`_consume_writeoff_anchor`、`_dispatch_code_review_checkpoint_worker` 的 `takeover_on_early_exit` / `takeover_plan_path` / `resume_run_id`、`_record_scheduled_early_exit_review`、`_emit_review_early_exit_signal`）
- 计划预写：`core/code_review.py`（`write_takeover_plan`）
- 提示词条款：`agents/code-review.md`（「续审接管（条件式）」段，位于「分批与并行」之后、「落盘纪律」之前）；条件渲染：`core/agent_runner/prompt_builder.py`（`_strip_code_review_takeover_section`）
- 守卫测试：`tests/test_review_early_exit_takeover.py`

## 溯源

- 2026-12-20 add-review-early-exit-takeover（spec/changes/add-review-early-exit-takeover） — 新建本能力：12-19/12-20 连续两夜全仓审查主 run 分片未派完即收工（12-20 实测 505 轮后以「b7 已派出，完成后依次派 b8–b22」收工、只覆盖 150/423），早退被折叠进通用覆盖缺口无法与 429/超时/排水区分、续审要等 5 分钟巡检 tick 且从零重写批次计划。本能力补：早退机械判定（计划缺批 ∧ 执行成功终态，锚 `gap_kind=early_exit`）、同迭代即时接管（目标 ≤60s，守卫与回退沿用锚分支）、批次计划接管（缺批 ∩ 剩余 + 尾批预写、`takeover_plan_path` 注记与条件条款）、连续 2 早退 `code_review_early_exit` info 信号（同日去重、不触发重派）
- 2026-12-21 fix-review-429-storm-and-run-at-default（spec/changes/fix-review-429-storm-and-run-at-default） — 补风暴收场边界：429 止损收场不判早退、其锚不做同迭代即时接管（沿 tick 通道续审，刚遇风暴退避一个巡检周期是自然退避）；早退判定排除项与既有即时接管断言不变
