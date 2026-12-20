## Deliverables

```yaml
- path: core/agent_runner/maintenance_runs.py
  kind: modify
- path: core/agent_runner/result_gate.py
  kind: modify
- path: core/agent_runner/prompt_builder.py
  kind: modify
- path: core/code_review.py
  kind: modify
- path: core/admin_monitor.py
  kind: modify
- path: agents/code-review.md
  kind: modify
- path: tests/test_review_early_exit_takeover.py
  kind: new
- path: tests/test_agent_prompt_contract_code_review.py
  kind: modify
- path: docs/help/guides/07-governance-safeguards.md
  kind: modify
- path: docs/help/en/guides/07-governance-safeguards.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/review-early-exit-takeover.md
  kind: new
- path: spec/knowledge/domains/code-review-lane/_domain.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/code-review-agent.md
  kind: modify
- path: spec/knowledge/domains/daemon-runtime/daemon-lifecycle.md
  kind: modify
- path: spec/knowledge/index.md
  kind: modify
```

## 1. 早退机械判定

- [ ] 1.1 `core/agent_runner/result_gate.py`：`CodeReviewResult` 增 `early_exit: bool = False` 与 `undispatched_batches: list | None = None`（dataclass 缺省，既有构造零影响）
- [ ] 1.2 `core/agent_runner/maintenance_runs.py`：收尾对账处（`_reconcile_review_batch_plan` 返回 `plan_missing_batches` 之后）计算 `early_exit = bool(plan_missing_batches) and 执行成功终态`——执行成功终态取既有判定（`run_ok` 为 True、无 429 止损标记 `[review_429_storm=true`、非 restart/timeout/error 收场）；命中时写 `result.early_exit=True`、`result.undispatched_batches=plan_missing_batches`；覆盖缺口锚 payload 增 `gap_kind`（早退为 `early_exit`，其余缺口沿既有原因或 `other`）与 `undispatched_batches`；`_log_lane_run_metrics` 增可选 `early_exit: dict | None` 转发 `_log_run_metrics`，run_metrics 行带 `early_exit=true` 与 `undispatched_batches=<n>`（不传时行不带该字段）
- [ ] 1.3 `core/code_review.py`：`write_pending_writeoff` / `read_pending_writeoff` 对 payload 新字段原样透传（不校验、不改既有键）

## 2. 同迭代即时接管

- [ ] 2.1 `core/admin_monitor.py`：把 `_run_code_review_checkpoint` 顶部的锚消费与续审派发段抽成 `_consume_writeoff_anchor(reason_hint=None)`（剃余 manifest、`attempts` 上限、单飞闸、夜窗顺延、429 归因拒绝、认领 `_claim_writeoff_resume_dispatch`、派发与 `_log_writeoff_resume_dispatch`），checkpoint 原位置改为调用该方法（行为逐字节不变，含日志文案）
- [ ] 2.2 `core/admin_monitor.py`：scheduled 全仓 run 的 worker 在 `run_code_review` 返回后，若 `getattr(result, "early_exit", False)` 为 True，记录 `takeover_t0`（主 run 收尾时刻）并立即调用 `_consume_writeoff_anchor(reason_hint="early_exit")`；派发成功时日志追加 `takeover=early_exit, takeover_latency_s=<n>`；守卫拒绝时留痕「即时接管被拒（原因），回退巡检通道」且不改锚；续审 run 返回后不得递归接管（续审自身的早退仍走既有 tick 通道与 attempts 上限）；锚不在册（缺口未超既有降格阈值未落锚）时锚消费空转、不派发，`early_exit` 分类与连续早退计数照常，不另写锚
- [ ] 2.3 `core/admin_monitor.py`：连续早退计数——以 `code_review_state.json` 或锚读取侧可得的历史为源，记录最近两个 scheduled 全仓 run 的 `early_exit` 判定；连续 2 个为 True 时经既有 `AdminStore.append({kind: SIGNAL})` 落 `code_review_early_exit` 信号（severity=info，evidence 含两 run id 与缺批数，同日去重）；一次非早退 scheduled run 清零；信号登记进 `signal_type` 词表与推荐动作文案

## 3. 批次计划接管

- [ ] 3.1 `core/code_review.py`：新增 `write_takeover_plan(project_root, resume_run_id, origin_run_id, remaining_files)`——读 `plan-<origin_run_id>.json`，取零结果行的批（批号与文件 ∩ remaining），剩余文件中不属于任何缺批的追加尾批 `b<max+1>`，原子写 `plan-<resume_run_id>.json`；origin 计划缺失 / 损坏返回 None；复用 `read_review_out_rows` 与 `covered_files` 判零结果行
- [ ] 3.2 `core/admin_monitor.py`：即时接管派发前调用 `write_takeover_plan`，成功则 run jsonl 重派注记增 `takeover_plan_path`（绝对路径），失败留痕「无计划可接管」不阻断派发
- [ ] 3.3 `core/agent_runner/maintenance_runs.py` + `core/agent_runner/prompt_builder.py`：`run_code_review` 从重派注记读 `takeover_plan_path` 入 detail；prompt_builder 单趟填充 `{takeover_plan_path}`，非空时渲染「续审接管」段（位于「分批与并行」之后、「落盘纪律」之前），为空时整段不渲染且 `{takeover_plan_path}` 占位符行一并移除
- [ ] 3.4 `agents/code-review.md`：增「续审接管（条件式）」段：计划已由框架按上一 run 未派发批写定于 `{takeover_plan_path}`，直接按计划派发、不允许重写 / 追加 / 合并批次；上一 run 在分片未派完时结束回合，本 run 全部子代理同步派发（`run_in_background: false`）并轮询分片到全覆盖、不允许在分片未齐时结束回合；再次早退会计入连续早退信号。措辞沿既有条款风格（允许 / 不允许），不含禁用词（破折号、MUST 等）

## 4. 测试

- [ ] 4.1 `tests/test_review_early_exit_takeover.py`：收尾对账——success 终态 + 计划缺批判早退（`early_exit`、`undispatched_batches`、锚 `gap_kind`、run_metrics 行）；429 止损标记收场 / error 收场 / 超时收场不判早退；锚 payload 新字段透传
- [ ] 4.2 `tests/test_review_early_exit_takeover.py`：即时接管——worker 在 run 返回 `early_exit=True` 后同迭代调用锚消费并派发（日志含 `takeover=early_exit` 与 `takeover_latency_s`）；夜窗 / 单飞 / attempts 耗尽 / 429 归因拒绝时回退且锚在册、不重复派发；非早退缺口不触发即时接管；续审 run 自身早退不递归接管
- [ ] 4.3 `tests/test_review_early_exit_takeover.py`：计划接管——`write_takeover_plan` 只含缺批（文件 ∩ 剩余）+ 尾批；origin 计划缺失 / 损坏返回 None 且派发照常；prompt 在 `takeover_plan_path` 非空时渲染条款、为空时不渲染且与改动前逐字节一致
- [ ] 4.4 `tests/test_review_early_exit_takeover.py`：连续早退信号——连续 2 个 scheduled 早退落一条 info 信号（同日去重）；单次不落；非早退 run 清零
- [ ] 4.5 `tests/test_agent_prompt_contract_code_review.py`：新增「续审接管」段锚点（`{takeover_plan_path}`、`run_in_background: false`、「不允许重写」），既有锚点与 verbatim 断言保持通过

## 5. 文档与知识页（按 /fenix-docs 开工）

- [ ] 5.1 `spec/knowledge/domains/code-review-lane/review-early-exit-takeover.md`（新建，knowledge 头 `capability=review-early-exit-takeover rev=1 sources=spec/changes/add-review-early-exit-takeover`）：早退判定条件、即时接管时序与守卫回退、计划接管、连续早退信号、与覆盖缺口 / tick 锚消费的分工、代码锚点段；`_domain.md` 能力表登记；`spec/knowledge/index.md` 的 code-review-lane 能力数 21 → 22 并更新时间
- [ ] 5.2 `spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md`：补「计划缺批 ∧ 成功终态 = 早退（gap_kind=early_exit），早退走同迭代即时接管、其余缺口走 tick」一句与溯源；`code-review-agent.md`：登记续审接管条款；`spec/knowledge/domains/daemon-runtime/daemon-lifecycle.md`：「writeoff 锚即时续审」补一句「早退缺口由 worker 同迭代先行消费，tick 通道为回退」
- [ ] 5.3 `docs/help/guides/07-governance-safeguards.md` + `docs/help/en/guides/07-governance-safeguards.md`：审查车道治理节增「审查在分片未派完时收工」小节（框架如何判定、同迭代接管、连续两夜会在告警里看到 `code_review_early_exit`），中英同批；随后按 /fenix-docs 交付清单再生成 llms.txt 与 manifest.json 并跑 docs-lint
