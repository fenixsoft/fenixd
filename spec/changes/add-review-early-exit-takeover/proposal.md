## Why

连续两夜（12-19、12-20）全仓审查主 run 在分片未派完时结束回合：12-20 编排者跑完 505 轮后以「b7 已派出，完成后依次派 b8–b22」收工，非交互模式下回合结束即进程退出，b7–b22 从未执行，只覆盖 150/423（65%）。现有安全网（批次计划对账 → 覆盖缺口降格 partial → pending-writeoff 锚 → 巡检 tick 消费锚派发续审）最终补齐了覆盖，但有两处浪费：① 续审要等下一个 5 分钟巡检 tick（实测主 run 结束 17:23:47Z → 续审派发 17:28:35Z）；② 续审 run 从零开始：重新写批次计划、重新分配 273 个文件，而主 run 已经写好的计划里 b8–b22 原封未动。早退本身没有专门的机械判定：它被折叠进通用「覆盖缺口」里，与 429 风暴、超时、排水终止无法区分，连续两夜发生也没有任何信号把它单独指出来。

## What Changes

- **早退机械判定**：run 收尾对账时，若批次计划存在「计划缺批」（零结果行的批）且 run 以 `success` 执行终态结束（非 error / 超时 / 排水 / 429 止损），判为 `early_exit`：`CodeReviewResult` 增 `early_exit=True`、`undispatched_batches=[...]`；覆盖缺口锚 payload 增 `gap_kind="early_exit"` 与 `undispatched_batches`；run_metrics 行带 `early_exit=true`。连续 2 个 scheduled run 早退时落一条 `code_review_early_exit` 信号（info，同日去重），把这一失效面从通用缺口里单独指出来。
- **同迭代即时接管**：`_run_code_review_checkpoint` 的 worker 在 `run_code_review` 返回且结果带 `early_exit=True` 时，立即在同一 worker 迭代内执行锚消费与续审派发（复用既有锚分支：剃余 manifest、attempts、单飞闸、夜窗顺延、429 归因拒绝），不再等下一个巡检 tick；即时派发因守卫被拒时回退既有 tick 通道。接管时延（主 run 结束 → 续审派发）目标 ≤ 60 秒；派发日志标注 `takeover=early_exit` 与 `takeover_latency_s`。
- **批次计划接管**：派发续审前，框架按主 run 计划中「计划缺批」的批（文件 ∩ 剩余 manifest）预写续审 run 的 `plan-<run_id>.json`，run jsonl 重派注记与 prompt 注入 `takeover_plan_path`；提示词增「续审接管」条款：计划已由框架写定、不得重写，必须同步派发（`run_in_background: false`）并轮询分片到全覆盖。剩余文件中不属于任何缺批的（主产物遗漏等）追加为尾批。
- **可观测**：`review-coverage-gap-enforcement` 知识页登记早退判定与即时接管；质量页不新增 UI（沿用覆盖缺口告警与「上轮入账」）。

## Capabilities

### New Capabilities

- `review-early-exit-takeover`: 审查 run 分片未齐即收工的机械判定（`early_exit` / `undispatched_batches` / `gap_kind`）、同迭代即时接管（≤60s，守卫与回退）、批次计划预写与接管注入、连续早退信号。

### Modified Capabilities

- `code-review-agent`: 新增「续审接管」提示词条款——框架预写的批次计划不得重写、同步派发、轮询到全覆盖。

## Impact

- 代码：`core/agent_runner/maintenance_runs.py`（收尾对账产出 `early_exit` / `undispatched_batches`，锚 payload 增字段，`CodeReviewResult` 增字段）、`core/agent_runner/result_gate.py`（`CodeReviewResult` 字段）、`core/code_review.py`（锚 payload 读写透传、`plan-<run_id>.json` 预写助手）、`core/admin_monitor.py`（锚消费分支抽成可复用方法；worker 在 run 返回后同迭代调用；计划预写；连续早退信号）、`core/agent_runner/prompt_builder.py` + `agents/code-review.md`（`{takeover_plan_path}` 条款）。
- 与既有机制的关系：巡检 tick 的锚消费保留为回退通道（即时派发被守卫拒绝、重启后恢复、非早退缺口）；`CODE_REVIEW_COVERAGE_GAP_MAX_RESUME` 上限与升级告警不变；排水终止 / 429 风暴 / 超时等非早退缺口行为不变。
- 非目标：不修编排者早退的根因（提示词已禁止，属模型行为；本 SPEC 让后果可判定、可即时补救）；不改覆盖缺口 2% 阈值；不改续审派发的夜窗与 429 守卫。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/07-governance-safeguards.md
knowledge_pages:
  - spec/knowledge/index.md
  - spec/knowledge/domains/code-review-lane/_domain.md
  - spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md
  - spec/knowledge/domains/code-review-lane/code-review-agent.md
  - spec/knowledge/domains/daemon-runtime/daemon-lifecycle.md
no_impact: ""
```
