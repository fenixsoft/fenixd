## Why

2026-12-21 夜的全仓兜底审查在派出 3 批后遇 429 风暴（3 个分片 60 秒内死亡），触发提示词「止损线」：编排者停止派发子代理、**自己逐文件审查剩余 398 个文件**。结果是一轮空心的全仓：覆盖门按 423/423 行判完整、`last_full_run_at` 推进 7 天，但编排者自述五个最大文件（admin_monitor 13K 行、runner 12K、maintenance_runs 7.7K、config 5.8K、prompt_builder 4K）只做了「结构清单 + 风险面抽查」，前端 141 文件「代表性抽查」；成本 $138、输入 206M token（正常夜 1–3M）；只发现 2 条。这条止损规则早于续审机制（覆盖缺口降格 + 锚 + 续审 + 早退即时接管），它的"保产出"在今天就意味着"贵 100 倍、浅得多、还让覆盖门与水位误判完成"。

风暴的诱因是午夜争用：自省、知识审计、代码审查（扇出 4）都在 00:00–00:05 起跑，429 是账户级限流。`run_at` 缺省回退自省时点，天然撞车。

## What Changes

- **BREAKING（行为）**：`agents/code-review.md`「429 处置」止损线改为「停派不自审」——触发止损后 MUST 停止派发子代理、收齐在飞分片、**MUST NOT 自审剩余文件**，按既有落盘纪律收尾并在统计行带 `[review_429_storm=true; failed_shards=<n>]`。剩余批次以「计划缺批」交给框架。
- **风暴收场走续审**：带止损标记且计划缺批的全仓档 run（manual_full / scheduled 全仓档）按覆盖缺口降格 partial、落锚（reason=coverage_gap，`gap_kind=review_429_storm`）、不自审所以不会出现"行齐而深度空"的覆盖；续审由既有 tick 通道派发（不即时接管：刚遇风暴，等一个巡检周期是自然的退避），并发按 429 记忆折减为 1；`last_full_run_at` 只在续审链补齐后推进（既有 full-cadence 规则，无需改动）。收尾对账留痕主产物行数与分片行数之比，让"自审占比"可见。window 档（`window_start` 非 None）风暴收场不降格不写锚：可见性由既有 `review_429_storm` 告警承担，未审文件由 ≤`full_every_days` 天的全仓兜底与文件再变更入窗重覆盖。
- **run_at 缺省错开**：`admin.code_review.run_at` 缺失或非法时，缺省 = `admin.self_review.run_at`（含其缺省）**+ 30 分钟**（跨日回绕），不再等于自省时点；显式配置照旧生效。模板与配置参考同步。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `code-review-agent`: 「周期窗口与自省同源」的触发时点回退改为「自省 run_at + 30 分钟」；新增「429 风暴止损不自审」要求（提示词条款与框架侧标记消费）。
- `repo-review-concurrency`: 新增「风暴收场按覆盖缺口续审」要求（partial / 锚 `gap_kind=review_429_storm` / tick 通道 / 并发折减 / 水位不推进 / 自审占比留痕）。

## Impact

- 代码：`agents/code-review.md`、`core/config.py`（`get_code_review_config` run_at 回退 +30min）、`core/agent_runner/maintenance_runs.py`（止损标记收场：`gap_kind=review_429_storm`、自审占比留痕、确保走缺口降格而非 success）、`.fenix/config.template.yaml`、`docs/help/reference/09-config.md`、知识页三处、提示词契约测试与 run_at 测试。
- 行为变化：止损后当晚覆盖不完整 → 续审在下一 tick 以并发 1 补齐；全仓档水位在续审补齐前不推进。显式配置 `run_at` 的用户零影响。
- 非目标：不改 429 三层节流的前两层（缺省降档、跨 run 记忆折减）、不改止损触发阈值（连续 3 个 60 秒内死亡）、不改 `full_every_days` 规则、不为 window 档风暴扩展锚续审（既有告警与全仓兜底重覆盖兜底，见 What Changes）。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/reference/09-config.md
  - docs/help/guides/07-governance-safeguards.md
knowledge_pages:
  - spec/knowledge/domains/code-review-lane/code-review-agent.md
  - spec/knowledge/domains/code-review-lane/repo-review-concurrency.md
  - spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md
  - spec/knowledge/domains/code-review-lane/review-early-exit-takeover.md
no_impact: ""
```
