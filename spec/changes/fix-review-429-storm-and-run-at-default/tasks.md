## Deliverables

```yaml
- path: agents/code-review.md
  kind: modify
- path: core/config.py
  kind: modify
- path: core/agent_runner/maintenance_runs.py
  kind: modify
- path: .fenix/config.template.yaml
  kind: modify
- path: tests/test_agent_prompt_contract_code_review.py
  kind: modify
- path: tests/test_code_review_429_throttle.py
  kind: modify
- path: tests/test_code_review_run_at.py
  kind: modify
- path: tests/test_review_early_exit_takeover.py
  kind: modify
- path: docs/help/reference/09-config.md
  kind: modify
- path: docs/help/en/reference/09-config.md
  kind: modify
- path: docs/help/guides/07-governance-safeguards.md
  kind: modify
- path: docs/help/en/guides/07-governance-safeguards.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/code-review-agent.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/repo-review-concurrency.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/review-early-exit-takeover.md
  kind: modify
```

## 1. 止损线改停派不自审

- [ ] 1.1 `agents/code-review.md`「429 处置」止损线改为：连续 3 个及以上子代理在派发后 60 秒内死于 429 时，立即停止派发子代理，等待并收齐在飞分片（已落盘分片不再重审），**不允许由编排者自审剩余文件**，按既有落盘纪律收尾并在统计行末追加 `[review_429_storm=true; failed_shards=<n>]`；剩余批次由框架按计划缺批接管续审。等待期间不允许以等待为由结束回合（轮询分片与不结束回合条款不变）。同步收口等待期自审指令：「429 处置-等待期间」与「等待与收集」中的「亲自审查未派发文件」「期间继续自审未派发文件」限定为止损触发前适用，止损触发后 MUST NOT 再自审剩余文件（只保留轮询分片、照常落盘、不以等待为由结束回合）。删除「转为自己逐文件审查剩余文件」。措辞沿既有允许 / 不允许风格，不含禁用词
- [ ] 1.2 `tests/test_agent_prompt_contract_code_review.py` + `tests/test_code_review_429_throttle.py`：止损条款锚点改为「不允许自审」「收齐在飞分片」「计划缺批接管」；移除「转为自己逐文件审查」断言；新增「止损后等待期间不自审」锚点断言（等待与收集条款不再指示止损后继续自审）；其余 429 条款（串行降档 / 指数退避 / 标记格式）断言保持

## 2. 风暴收场按覆盖缺口续审

- [ ] 2.1 `core/agent_runner/maintenance_runs.py`：收尾对账在 `review_429_storm` 为真且计划缺批时确保走覆盖缺口降格（partial + 告警 + 锚），锚 `gap_kind` 沿既有 `review_429_storm`；早退判定排除项保持（已排除）；收尾日志增「自审占比」留痕 `self_reviewed_rows=<主产物行数> shard_rows=<分片行数>`（止损收场时必留，其他收场不留）。缺口降格分支仅全仓档可达（既有 `manual_full` / `window_start is None` 门），window 档风暴收场不写锚不降格、不新增分支（既有 `review_429_storm` 告警两档均落，边界见 spec）
- [ ] 2.2 `tests/test_review_early_exit_takeover.py`：补回归断言——带 `review_429_storm` 标记收场的 run 不判早退、其锚不被 worker 同迭代接管（沿 tick 通道）；补断言 window 档（`window_start` 非 None）风暴收场不写缺口锚、不走降格；既有即时接管断言保持

## 3. run_at 缺省错开

- [ ] 3.1 `core/config.py`：`get_code_review_config` 的 `run_at` 缺失 / 非法回退改为「`admin.self_review.run_at` 生效值（经 `_validated_run_at`，含其缺省）+ 30 分钟，跨日回绕」；显式合法值原样生效；非法值留痕口径不变
- [ ] 3.2 `.fenix/config.template.yaml`：`admin.code_review` 注释段 `run_at` 说明改为「缺省＝自省 run_at + 30 分钟（错开午夜网关争用），跨日回绕」
- [ ] 3.3 `tests/test_code_review_run_at.py`：缺省回退断言改为自省 +30 分钟（含 23:45 → 00:15 回绕与自省缺省 02:00 → 02:30），非法值回退同口径；显式值断言不变

## 4. 文档与知识页（按 /fenix-docs 开工）

- [ ] 4.1 `docs/help/reference/09-config.md` + `docs/help/en/reference/09-config.md`：`admin.code_review.run_at` 缺省说明改为「自省 + 30 分钟」；`docs/help/guides/07-governance-safeguards.md` + `docs/help/en/guides/07-governance-safeguards.md`：审查车道治理节补「限流止损后停派、剩余批次由续审接管、水位在补齐后推进」一段，中英同批，随后按 /fenix-docs 交付清单再生成 llms.txt 与 manifest.json 并跑 docs-lint
- [ ] 4.2 `spec/knowledge/domains/code-review-lane/code-review-agent.md`（触发时点缺省 + 止损不自审）、`repo-review-concurrency.md`（止损条款与风暴收场续审、自审占比留痕）、`review-coverage-gap-enforcement.md`（`gap_kind=review_429_storm` 归类）、`review-early-exit-takeover.md`（风暴收场不即时接管的边界句）；各页溯源段登记本 SPEC
