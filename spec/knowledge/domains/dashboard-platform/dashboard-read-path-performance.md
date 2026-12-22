# 读路径性能治理

<!-- knowledge: capability=dashboard-read-path-performance rev=5
     sources=spec/archive/2026-09-21-fix-dashboard-read-path-performance,spec/archive/2026-10-06-fix-run-cleanup-attach-spec-archive,spec/knowledge/_inbox/done/specs-api-read-path-triple-scan.md,spec/archive/2026-11-17-fix-specs-api-latency,spec/changes/fix-dashboard-page-load-performance -->

dashboard 读路径的延迟与有界性治理：`/api/specs` 单趟读 + 温读响应级复用、缓存按 spec 增量重算、归档候选分组 memo、run 元数据尾读、runs 清扫有界可审计。

## 规则

- `/api/specs` 列表读路径为单趟结构：取数与失效签名同趟产出（`SummaryIndex.get_with_signature`），签名与响应体出自同一次扫描（同趟原子），聚合本身零额外 stat；条件请求协商在 handler 内联完成，304/200 双路径均单趟。MUST NOT 为该端点单独预扫描全 spec 签名——表驱动 304 短路发生在 route handler 调用之前、彼时无取数可复用，独立预扫描会使读路径呈「签名一趟 + 取数一趟 + 发头前复核一趟」的三趟形态；同趟原子也使 `_json` 发头前签名复核对本端点不适用。
- `/api/specs` 温读响应级复用（fix-dashboard-page-load-performance D1）：缺省 page 形态的请求先经 `SummaryIndex.warm_specs_response` 槽内探针——`invalidation_signature()` 同键集扫描未变且槽内有上轮响应字节时直接复用（免重算摘要下游、免重序列化，`_send_json_body` 直发附当前 ETag）；探针翻变走既有 `get_with_signature()` 全趟重建并 `warm_put` 回填。复用判定与回填均在项目槽锁内原子完成；带 page 翻页变体不参与复用（走全趟，槽内单条目语义不受翻页变体污染）；签名不可得降级无条件 200（宁缺不假）。温读端到端预算 ≤200ms（基线 441–567ms，复用命中实测 ~94–115ms）。
- 温读成本中心实证（2026-12-04 cProfile，Fenix Harness 主树 623 spec / 693KB 响应体）：翻变前温读 419ms 中 ~78% 落在 `_spec_dep_sigs` → `resolve_spec_dir` → `_archive_candidate_pairs`——每个活跃目录缺失的 spec 每请求重付归档候选分组纯 CPU 正则（~574 spec × ~570 归档目录 ≈ 68 万次正则 match/请求）；per-spec 质量门禁合成与 657KB 序列化**不在**温读路径（缓存命中不跑 spec_summary，序列化仅 ~6ms）。对症下沉 = `_archive_candidates_cached`（分组结果按归档根目录签名 + TTL memo，与 `_archive_dir_entries` 同款失效纪律；共享只读 dict，消费方 MUST NOT mutate——`archive_dir_map` 墓碑补登记经浅拷贝 + 重建 list 落笔）。修后温读全趟 107ms。
- 跨项目读并发由 SummaryIndex 按项目分槽锁治理：每项目一把 RLock（`dict.setdefault` 原子建槽），同项目内取数/快照/签名互斥且槽锁可重入（槽锁内重入同槽不死锁），跨项目读写互不阻塞——任一项目的冷/增量重建不得阻塞其他项目的读请求；锁纪律由 SPEC 摘要内存索引能力页承载。
- SummaryIndex 失效语义：STATE.md 签名变化时保留既有 spec 缓存条目，仅重算新增的、已删除的、或自身状态/依赖签名发生变化的 spec；仅 STATE 条目字段变化（依赖文件全未变）也必须重算该 spec；全量重建仅用于首次构建与索引损坏场景。
- runs 目录扫描复用：`spec_summary` 复用已预扫描的 `_runs_by_spec_sigs` 映射（每个目录每轮只 glob 一次），MUST NOT 为每个 spec 重新遍历整个 runs 目录；计算 N 个 spec 摘要时 runs 目录 glob 次数为常数。
- run 元数据尾读：`_read_run_lines` 优先从文件尾部按字节窗口 seek 读取，仅窗口内取不全末 N 行（行长超过窗口）时回退全量逐行读取；正确性约束不变——MUST NOT 从行的中间截断导致末行被误解析（避免把已完成 run 误判为 running），回退路径的 `classify_run` 判定与全量读取一致。
- runs 清扫有界可审计：daemon 周期任务把终态 run 产物移入归档，并对归档目录做无主产物按天龄的兜底清理（活跃目录的有界性由「终态即移出」保证，归档目录不设容量上限）；删除记录日志（删除数量与条目名可追溯），单轮删除量有上限或分批，MUST NOT 静默大批量删除。
- watcher 中关于 runs 保留语义的注释与清扫器的实际生效行为保持一致。

## 代码锚点

- 主实现：`core/dashboard/data/summary.py`（SummaryIndex 增量失效与同趟聚合、`warm_specs_response`/`warm_put` 温读复用槽）、`core/dashboard/data/runs.py`（run 尾读与 runs 清扫）
- 单源符号：`core/dashboard/data/summary.py:SummaryIndex.get_with_signature`
- 归档候选分组 memo：`core/dashboard/data/spec_docs.py:_archive_candidates_cached`（单源 `_archive_candidate_pairs`，`resolve_spec_dir`/`archive_dir_map` 共同消费）
- 消费方：`core/dashboard/routes/spec_routes.py`（/api/specs 读端点：温读探针 + 全趟回填）、`core/dashboard/routes/base.py`（`_send_json_body` 缓存字节直发通道）、`core/dashboard/watcher.py`（SSE 广播）
- 守卫测试：`tests/test_specs_api_perf_guard.py`（单趟结构性预算、温读复用/翻变重建）、`tests/test_dashboard_index.py`（槽内缓存翻变回退）、`tests/test_dashboard_index_incremental.py`（增量失效）

## 溯源

- 2026-12-04 fix-dashboard-page-load-performance（spec/changes/fix-dashboard-page-load-performance/） — 温读响应级复用（槽内签名→响应字节缓存，预算 ≤200ms）、归档候选分组 memo 对症下沉（profile 实证成本中心为 per-spec 归档候选重分组，非门禁合成/序列化；修后温读 419ms→107ms、复用命中 94–115ms）
- 2026-09-21 2026-09-21-fix-dashboard-read-path-performance（spec/archive/2026-09-21-fix-dashboard-read-path-performance） — SummaryIndex 缓存由「STATE 变化即全丢」改为按 spec 增量失效；runs 目录取消 per-spec 全目录 glob；run 尾读改字节窗口 seek；`runs.keep` 由死键落地为真实归档清理消费点
- 2026-10-06 2026-10-06-fix-run-cleanup-attach-spec-archive（spec/archive/2026-10-06-fix-run-cleanup-attach-spec-archive） — `runs.keep` 消费点已随该归档废除；归档目录清理改为无主产物按天龄兜底（无容量上限），清扫可审计与批次上限约束保留
- 2026-11-08 specs-api-read-path-triple-scan（spec/knowledge/_inbox/done/specs-api-read-path-triple-scan.md） — 折叠 /api/specs 读路径单趟治理：取数与失效签名同趟（get_with_signature）、不经表驱动通道与发头前复核不适用、守卫测试结构性预算
- 2026-11-08 fix-specs-api-latency（spec/archive/2026-11-17-fix-specs-api-latency/） — /api/specs 三趟并一趟正式落地（自含 handler 内联协商、独立预扫描禁令）、SummaryIndex 实例级单锁改按项目分槽锁（跨项目锁排队消除；锁细则在 SPEC 摘要内存索引页）
