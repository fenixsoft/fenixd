# 验证报告：fix-review-writeoff-chain-and-terminal-dedup

> ⚠️ 本报告由框架于 2026-12-19T12:46:20Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-19T12:46:14.172818+00:00+run-result@mtime1797684378684140996

## 结论：✅ 通过（verified）

**状态：verified — 13/13 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 13/13 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 13 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 7.41M |
| 本链增量 Token（输出） | 0.12M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| dedup-terminal-hit-creates-recurrence | upsert_findings 相似命中 resolved / ignored 条目时按新发现插入 open 条目并写 recurrence_of，既有条目 recurrence_count+1 且不重开、不改展示字段、不追加别名，返回值 inserted 与 recurrence_opened 均计 1——行为级直调验证（tasks 2.1） | pass | 0/2 | - |
| dedup-open-hit-merges-and-prefers-open | upsert_findings 相似命中 open 条目仍走合并刷新：alias_titles 追加新措辞、merged_similar 计 1、fingerprint/item_id/first_seen_at/status 不变；同位置 open 与终态候选并存时优先合并 open（终态条目不新建复发兄弟）（tasks 2.1） | pass | 0/2 | - |
| dedup-exact-fp-terminal-counts-recurrence | 精确指纹命中 resolved 条目：不新增条目、不重开、recurrence_count 由缺省变 1、last_seen_at 刷新、状态保持 resolved；返回值含新增 recurrence_opened 键（tasks 2.2） | pass | 0/2 | - |
| dedup-far-or-low-sim-no-merge | 同文件行距 80（标题相似 0.9）与行距 5（相似度低于 0.55 阈值）两种情形均按新条目插入、新条目无 recurrence_of、不计 merged_similar / recurrence_opened（spec 场景：远距离或低相似不合并） | pass | 0/2 | - |
| writeoff-protect-band-core | resolve_snapshot 保护带：first_seen_at 晚于 protect_first_seen_after 的 open 条目不核销（返回值 protected 计 2）、早于保护时刻的照常置 resolved（snapshot_closed）、in_spec / ignored 不动、first_seen_at 缺失按受保护处理；相似对账迁移分支不受保护带影响（观测相似的 open 条目照常迁移保持 open）（tasks 1.1） | pass | 0/2 | - |
| writeoff-normal-run-no-protect | 普通全仓 run（不传 protect_first_seen_after）无保护带：昨夜入账与新近入账的未观测 open 条目均照常置 resolved（与改动前口径一致）（tasks 4.1 普通全仓 run 场景） | pass | 0/2 | - |
| writeoff-chain-ids-root-param | redispatch_chain_run_ids 以链根为入参向后代展开全链（含同链兄弟重派 run）；以重派子 run 自身 id 入参在扁平链下只返回本 run、取不到祖先（tasks 1.2 链集与入参契约锁定）；read_review_out_rows 读取 out-<run_id>.jsonl 产物行（观测集跨链累计的读取原语） | pass | 0/2 | - |
| pytest-writeoff-chain-suite | tasks 4.1 新增测试套件 tests/test_code_review_writeoff_chain.py 全部通过（resolve_snapshot 保护带 + run_code_review 续审链路观测集跨链累计 + 祖先产物损坏按空集） | pass | 0/2 | - |
| pytest-dedup-similarity-suite | tasks 4.2 改写后的 tests/test_code_review_dedup_similarity.py 全部通过（终态相似命中新建条目、ignored 同样新建、精确指纹命中终态只计复发、open 与终态候选并存取 open、新条目可被修复链选批） | pass | 0/2 | - |
| readside-recurrence-passthrough | read_code_review_items 随行透传 recurrence_of / recurrence_count（无归一、缺省不补），open 与 resolved 行均可带出（tasks 3.1） | pass | 0/2 | - |
| fixture-registry-and-ledger | 注册夹具项目 recfix-fixture（Registry.add_project fixture=True，/tmp 临时路径）并注入带 recurrence_of 的 open 条目与 resolved 前驱条目，供 api / web 读侧场景消费 | pass | 0/2 | - |
| api-items-recurrence-field | GET /api/code-review/items 对夹具项目透传 recurrence_of 字段：open 复发条目行带 recurrence_of 指向 resolved 前驱（depends_on fixture-registry-and-ledger；路由出处 core/dashboard/routes/base.py:840） | pass | 0/3 | - |
| web-quality-recurrence-tag | 项目质量页问题表对带 recurrence_of 的条目渲染「复发自 <recurrence_of 前 8 位>」标签(语言无关断言取来源条目 id 前 8 位，title 属性含全 id）（depends_on fixture-registry-and-ledger；navigate 出处 core/dashboard/static/src/pages/projects/list.tsx:2738；SPA 为 hash 路由（config.ts history.type=hash、生产 publicPath=./ 为相对资源刻意设计），入口必须 /#/projects/<name>?tab=quality，裸 history 路径深链会因相对资源 404 白屏） | pass | 0/2 | - |

## 本轮场景集变更

场景集与持久化集一致，无变更。

