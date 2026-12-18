## Context

复盘（2026-12-18，`.history/cr-retro/RETROSPECTIVE.md`）确立的事实：近 30 夜审查 126 条/夜，其中 robustness / consistency / maintainability 三类占 77% 却只贡献 15% 的 major；correctness + security 占 18% 流入、贡献 81% 的 major。审查器按文件新鲜度分配精力（`ls -la` 看 mtime、`git show` 看最近提交），刚被碰过的文件 0.72 条/夜、30 天未碰 0.036；修复器每晚为修 ~118 条碰 ~60 个产品文件，每次触碰触发一次再深挖。76% 的发现是评判类而非有限缺陷集，台账把两者同等入账、同等送修，是循环持续的根本原因。

现有机制：`upsert_findings`（core/code_review.py）按精确指纹去重后全量入账；severity 门限 `severity_batch_gate_enabled`（现关）只管修复节奏不管入账；修复器提示词无写入约束，HEAD 上 8,539 行含 `code-review item <id>` 注记、修复批新增行 ≥33% 是注释；标题相似度阈值 0.55 与 difflib 逻辑已存在于快照核销对账（`WRITEOFF_TITLE_SIMILARITY_THRESHOLD`，2026-10-24 台账全量复核：同缺陷双指纹对集中于 ≥0.82，同组跨指纹对中 ≥0.55 仅 228/55,979）。

## Goals / Non-Goals

**Goals:**
- 台账只装有限缺陷集：major+，或 correctness/security 的 minor；`regression-` 来源豁免。
- 审查器按同一口径上报，省掉注定被丢弃的产出，让丢弃计数成为漂移信号。
- 同一问题的措辞漂移合并到既有条目，复发可见（`recurrence_count`）。
- 修复器不再为每条修复夹带解释性注释 / 编号注记；改动规模有界并留痕。
- 入账统计（入 / 合并 / 丢弃）与卫生指标可见。

**Non-Goals:**
- 不改修复节奏（severity 门限保持现状，与本 SPEC 正交）。
- 不改审查范围 / 并发 / 429 治理（`scope`、`repo_code_review_concurrency` 等不动）。
- 不做质量趋势卡（另立 SPEC）。
- 写入卫生本 SPEC 只度量与留痕，不阻断、不重试。
- 不清理存量 `code-review item` 注记与存量注释。

## Decisions

### D1 准入在入口丢弃，不分册留存

被挡掉的发现在 `upsert_findings` 入口直接跳过，只计数。备选「写 `suggestions.jsonl` 分册」保留了审查器产出的可见性，但多一份 22MB 级文件、多一条读侧与看板面，而复盘表明这些产出 76% 是随代码量再生的评判，留存价值低；漂移可观测性由 `skipped_admission` 计数承担（审查器若又开始大量产出 info，计数会先动）。用户已选直接丢弃。

### D2 规则形态：固定集合 + 两档配置，不做类别白名单可配

`defect` 档的 admitted 集合硬编码为 severity ∈ {critical, major} ∪ (minor ∧ category ∈ {correctness, security})，配置只切 `defect` | `all`。备选「类别集合可配」会给设置页与校验多一组自由度，而近 30 夜数据里 concurrency / performance 合计 2 条，不足以支撑可配；日后需要时在 `_ADMITTED_MINOR_CATEGORIES` 单点扩表即可。`all` 档保留逐字节旧行为，作回滚通道与灰度对照。

### D3 提示词同步收窄，入账门仍是硬保证

只改入账门（备选）改动最小，但审查器照旧产出 104 条/夜注定被丢弃的发现——审查成本不变，且丢弃计数失去「漂移信号」意义（恒 ~80%）。同步收窄后，丢弃计数接近 0 才是正常态，一旦回升即说明审查器口径漂移，比门限更有诊断价值。两处规则 MUST 同源表述；入账门不受提示词约束力影响。

### D4 已报标题对照走独立文件，不内联进主 prompt

420 个文件 × 近 30 天标题全量内联可达数百 KB，超提示词体量上限且每轮都付。改为派发时写 `recent-titles-<run_id>.json`（每文件 ≤20 条），主 prompt 只引路径并要求上报前按文件查；子代理派发时由编排者内联该批文件的清单（每批通常 ≤30 个文件，体量可控）。备选「不注入、只靠入账相似合并」能挡住重报入账，但审查器仍会把 token 花在重报上，且无记忆是底噪（0.036/文件/夜）的直接来源。

### D5 相似去重：difflib 比值 0.55 + 同文件 ±30 行 + 别名表

- 阈值复用 0.55：10-24 全量复核显示同缺陷对集中于 ≥0.82，0.55 留出措辞漂移余量且跨缺陷误合比例极低（228/55,979）。
- 行窗 ±30：同一问题的行号随插入删除漂移，复盘实测重报对多在同函数内；无行窗会把同文件两个标题相近的不同缺陷误合。
- 别名表（上限 5）：合并时把新措辞记入 `alias_titles`，后续与标题及全部别名比对，避免「A→B 合并、C 更像 A 不像 B」的链式漂移漏合。
- 不重开终态：与精确指纹分支一致（status 不动），改以 `recurrence_count` 计数——这把「修完又报」从不可见变成可聚合的复发率。
- 性能：`_apply` 内按 file 建索引，候选先过行窗再算 ratio，每条发现最多 50 个候选；13.7K 条台账、百级发现/轮，实测毫秒级。
- 备选「MinHash / embedding」引入依赖与阈值调参，收益不明确；备选「file+line 作键」把行号漂移当成新问题，正是现状的缺陷。

### D6 写入卫生：提示词硬规则 + 机械扫描只留痕

三条规则写进 `agents/code-fix.md`「写入卫生」段；机械扫描在批收尾产出三项指标（注释行、编号注记行、超限条目）入日志与链 rollup。本 SPEC 不阻断：阻断会触发修复批重试链，一次重试的 token 与时间成本远超几行注释，且基线未知时阈值难以定准。备选「框架自动剥离注记」要改写代码文本，误伤 docstring 内合法引用的风险不值得。先度量两周，再决定是否升级为阻断（见 Open Questions）。

### D7 入账统计落独立文件，不查 run_metrics

`ingest-stats.json` 覆盖写、`read_progress` 透出：质量页进度接口已有轮询，顺带带回一行文案最省；备选「读 run_metrics 最新 code-review 行」要把进度读侧耦合到指标索引与归档路径，收益只是省一个小文件。

### D8 存量零迁移

部署时台账里的 open 条目（任意严重度）照常走既有修复；快照核销只看 open 条目本轮是否再观测到，与准入无关；`severity_deferred` 标记不受影响。准入从下一次审查生效。

## Risks / Trade-offs

- [审查器把 minor 标成 major 以保住上报] → 监控 `major+/100 当日改动文件`（当前噪声带 1–5），连续两周翻倍即收紧提示词或改为准入谓词加 category 约束；入账门对 major 不设类别限制是刻意取舍（robustness 的 15 条 major 是真缺陷）。
- [一致性评判被改标 correctness 混入] → correctness minor 约 16/夜，可每周抽 20 条人工判读；若污染明显，对 correctness minor 要求 `description` 含触发场景。
- [相似去重误合两个不同缺陷] → 行窗 ±30 + 0.55 阈值 + `merged_similar` 计数可审计；误合表现为条目 `alias_titles` 语义分叉，读侧可见。
- [审查器不读对照文件] → 入账相似合并仍兜底；`merged_similar` 持续偏高即说明对照段未生效。
- [丢弃计数失去 info 的历史可见性] → 入账前的台账历史完整保留；新流量只剩缺陷，是预期行为。
- [卫生扫描启发式误计注释] → 指标只留痕不阻断；docstring 块内判定用简单状态机，误差可接受。
- [提示词两处规则漂移] → 准入谓词与提示词段在 tasks 中成对交付，知识页 `review-ledger-admission` 同页登记两处口径。

## Migration Plan

1. 合入后 `admin.code_review.ledger_admission` 缺省 `defect`，下一次 scheduled 审查即生效；无需重启。
2. 回滚：配置切 `all`（入账口径即刻回旧）；提示词与对照文件随代码回退。
3. 观察一周：`ingest_stats`（入/合并/丢弃）、`chain_rollup.hygiene_*`、`major+/100 改动文件`。

## Open Questions

- admitted minor 类别是否扩到 `concurrency` / `performance`（近 30 夜各 1 条，暂不扩）。
- 写入卫生基线出来后，是否把「编号注记行 > 0」升级为阻断（需配套重试契约）。
- 质量趋势卡（密度 / 供料比 / 复发率 / 卫生指标）另立 SPEC。
