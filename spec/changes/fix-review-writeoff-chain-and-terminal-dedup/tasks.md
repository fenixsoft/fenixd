## Deliverables

```yaml
- path: core/code_review.py
  kind: modify
- path: core/agent_runner/maintenance_runs.py
  kind: modify
- path: core/dashboard/data/code_review.py
  kind: modify
- path: core/dashboard/static/src/services/dashboard.ts
  kind: modify
- path: core/dashboard/static/src/pages/projects/components/QualityTab.tsx
  kind: modify
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: tests/test_code_review_writeoff_chain.py
  kind: new
- path: tests/test_code_review_dedup_similarity.py
  kind: modify
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: docs/help/en/guides/08-dashboard.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/code-review-items.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md
  kind: modify
```

## 1. 快照核销观测集跨链累计与保护带

- [x] 1.1 `core/code_review.py`：`resolve_snapshot(project_root, observations, now=None, protect_first_seen_after=None)` 新增可选参数（ISO 时刻，经 `_parse_gate_ts` 同款解析入口；不可解析按无保护带并 warn-once）；在「未命中 ∧ open ∧ 不在保护带」判定处，`first_seen_at` 晚于保护时刻的条目按已观测处理（状态与全部字段不变、不计入 `snapshot_closed`）；保护带 MUST NOT 影响 `in_spec` / `ignored` 跳过分支与相似对账迁移分支；保护带判定 MUST 同时作用于锁外预计算与锁内 `_apply` 两处未命中 open 收集（现状两处各自收集），被保护条目不参与 1:1 领用竞争；条目 `first_seen_at` 缺失 / 不可解析时按受保护处理并留痕（宁锁勿白洗，与 fingerprint 缺失跳过核销同取向）；返回值新增 `protected`（受保护条数）
- [x] 1.2 `core/agent_runner/maintenance_runs.py`：核销前观测集构造改为「本 run `findings` ∪ 链上其余 run 产物行发现」——`redispatch_of` 非空时以链根为入参取 `redispatch_chain_run_ids(project_root, redispatch_of)`（该函数自入参 run 向后代展开、先根后链；以本 run 自身 id 入参在扁平链下只返回本 run、取不到祖先；`redispatch_of` 恒指向链根，与覆盖门 `cumulative_covered_files` 同款入参，见 maintenance_runs.py:4637-4638 现行调用），祖先集 = 链上除本 run 外全部 run（含链根与同链兄弟重派 run），对每个祖先 run 经 `read_review_out_rows` 取结果行的 `findings`（缺失 / 损坏按空集并 WARNING 留痕），与本次 findings 合并后再做既有指纹现算与 1:1 去重；`redispatch_of` 为空（普通全仓 run）行为不变
- [x] 1.3 `core/agent_runner/maintenance_runs.py`：`redispatch_of` 非空时读链根 run manifest 的 `requested_at` 作为 `protect_first_seen_after` 传入 `resolve_snapshot`；manifest 缺失 / 无 `requested_at` 时不传并留痕；抢救落账路径（`_salvage_upsert_and_writeoff_anchor`）不执行核销，无需改动

## 2. 终态相似命中改为新建条目

- [x] 2.1 `core/code_review.py`：`upsert_findings._apply` 相似命中分支按既有条目 `status` 分流——`resolved` / `ignored`：按新发现插入新条目（`status=open`、自己的 `item_id` / `fingerprint` / `first_seen_at` / 展示字段），写 `recurrence_of: <既有 item_id>`，既有条目 `recurrence_count += 1`、不改展示字段、不追加别名、不重开，`inserted += 1` 且 `recurrence_opened += 1`；`open` / `in_spec`：维持现行合并（刷展示字段 + `alias_titles`，计 `merged_similar`）；候选筛选优先 open 条目（同位置同时存在 open 与终态候选时取 open 合并）
- [x] 2.2 `core/code_review.py`：精确指纹命中 `resolved` / `ignored` 条目时递增 `recurrence_count`（其余沿既有「仅刷新展示字段」分支，不重开）；返回值新增 `recurrence_opened`（`inserted` 的子集）；`_salvage_upsert_and_writeoff_anchor` 透传新键
- [x] 2.3 `core/code_review.py`：已报标题对照文件（`recent-titles-<run_id>.json`）生成逻辑保持不变（新条目自然进入下次对照）

## 3. 读侧

- [x] 3.1 `core/dashboard/data/code_review.py`：`read_code_review_items` 随行透传 `recurrence_of` / `recurrence_count`（无归一、缺省不补）
- [x] 3.2 `core/dashboard/static/src/services/dashboard.ts` + `pages/projects/components/QualityTab.tsx` + `locales/zh-CN.ts` + `locales/en-US.ts`：问题行类型增 `recurrence_of?: string`；表格标题列对带 `recurrence_of` 的行渲染次级标签「复发自 {item_id}」（截取前 8 位，title 显示全 id），中英双语键

## 4. 测试

- [x] 4.1 `tests/test_code_review_writeoff_chain.py`：覆盖 `resolve_snapshot` 保护带（`first_seen_at` 晚于保护时刻的 open 条目不核销、早于的照常核销、`in_spec`/`ignored` 不受影响、不可解析保护时刻按无保护带）；覆盖 `run_code_review` 续审路径（构造主 run 入账 28 条 open + 续审 run 携带 `redispatch_of` 完成 36 文件、产物齐全 → 28 条全部 open；主 run 产物缺失 → 保护带仍保 28 条 open；链前 3 天的 open 条目被核销；`redispatch_of` 为空的普通全仓 run 无保护带、昨夜未修条目照常核销）；覆盖祖先产物损坏按空集并留痕
- [x] 4.2 `tests/test_code_review_dedup_similarity.py`：改写「已修复条目被换措辞重报」场景为新建条目（`recurrence_of` 指向旧条目、旧条目 `recurrence_count`=1、`alias_titles` 不变、`status` 不变、`inserted`=`recurrence_opened`=1）；新增 `ignored` 命中同样新建、精确指纹命中终态只计复发、同位置 open 与终态候选并存时合并 open、新条目可被修复链选批

## 5. 文档与知识页（按 /fenix-docs 开工）

- [x] 5.1 `spec/knowledge/domains/code-review-lane/code-review-items.md`：「指纹去重」规则改为终态命中新建条目 + `recurrence_of`；「全仓快照核销」补观测集跨链累计与链内新入账保护带；溯源段登记本 SPEC
- [x] 5.2 `spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md`：补「续审核销观测集与覆盖门同链累计口径、保护带锚定链根 requested_at」一句与溯源
- [x] 5.3 `docs/help/guides/08-dashboard.md` + `docs/help/en/guides/08-dashboard.md`：质量页问题表增「复发自」标签说明，中英同批；随后按 /fenix-docs 交付清单再生成 llms.txt 与 manifest.json 并跑 docs-lint
