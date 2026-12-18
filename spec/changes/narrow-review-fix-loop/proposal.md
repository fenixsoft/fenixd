## Why

周期性代码审查 + 自动修复三个月清掉 13,713 条发现（94% 是 info/minor），但新代码的 major 密度持平、修复器成了 43% 代码行的作者、每夜仍有 ~120 条新发现。复盘（`.history/cr-retro/RETROSPECTIVE.md`）定位到根因：台账把「评判」（可能冗余、可以更准、与惯例不一致）和「缺陷」同等入账并同等送修，而评判的供给随代码量无限再生，修复触碰又触发深审再挖——流入与修复互为燃料。本 SPEC 把台账准入收窄到有限缺陷集（major+，或 correctness/security 的 minor），同步收窄审查提示词、约束修复器写入、升级去重，让审查→修复循环的目标集合有界。

## What Changes

- **BREAKING（行为）**：审查发现入账新增准入门——只有 `critical`/`major`，或 `minor` 且 `category ∈ {correctness, security}` 的发现进入 `items.jsonl`；其余（`info`、其他类别的 `minor`、未知档位）在 `upsert_findings` 入口直接丢弃，只记计数与一条 warn。`regression-` 前缀条目豁免。新配置键 `admin.code_review.ledger_admission`（`defect` 缺省 | `all` 兼容旧口径），非法值回退 `defect` 并告警。
- **审查提示词同步收窄**：`agents/code-review.md` 增「发现准入」段——审查器只按同一规则上报；`info` 档废除；导致错误行为的健壮性/一致性问题按 `correctness` 上报。入账门仍是硬保证，提示词收窄是为了省审查产出与让丢弃计数成为漂移信号。
- **已报标题对照**：派发时框架从台账生成 `recent-titles-<run_id>.json`（每文件近 30 天最多 20 条已入账标题），提示词要求上报前查该文件条目、换措辞重报视为未上报；子代理派发时内联该批文件的已报标题。
- **去重升级**：入账时无精确指纹命中的发现，与同文件 ±30 行内既有条目做归一化标题相似度比对（阈值复用 0.55，含 `alias_titles`），命中即按同一条目刷新而非新增，不重开终态；命中非 open 条目时递增 `recurrence_count`。
- **修复器写入卫生**：`agents/code-fix.md` 增「写入卫生」段——默认不新增注释/docstring（例外：`fenix-ignore` 标记、≤1 行非显然行为说明）、禁止 `code-review item <id>` 类台账编号注记、每条修复产品代码改动 ≤30 行（超出须在 `reason` 说明）。批收尾机械扫描分支提交产出三项卫生指标（注释行新增、编号注记行、超限条目数）入链 rollup 并 WARNING 留痕，本 SPEC 不做阻断。
- **可观测**：入账统计（入账 / 相似合并 / 准入丢弃）落 `.fenix/code-review/ingest-stats.json`，`read_progress` 透出，质量页审查卡片显示一行「上轮入账 …」；run_metrics 行带 `admission_skipped`。

## Capabilities

### New Capabilities

- `review-ledger-admission`: 审查台账准入门——准入谓词（major+ 或 correctness/security 的 minor，`regression-` 豁免）、配置键 `admin.code_review.ledger_admission` 与回退缺省、入口丢弃与计数、入账统计落盘与读侧透出。

### Modified Capabilities

- `code-review-items`: 「指纹去重」要求扩展为「精确指纹 + 同文件邻域标题相似度」两级去重；命中既有条目（含终态）按同一条目刷新、不重开；非 open 命中递增 `recurrence_count`；新增 `alias_titles` 别名表（上限 5）。
- `code-review-agent`: 新增「发现准入与已报标题对照」要求——提示词只按准入规则上报、`info` 废除、框架生成已报标题对照文件并在派发 prompt 中引用。
- `code-fix-agent`: 「写权限与产物契约」要求扩展——写入卫生三条（默认无新注释/docstring、禁台账编号注记、每条 ≤30 行需说明）。
- `code-fix-lane`: 新增「修复写入卫生核查」要求——批收尾扫描分支提交产出卫生指标入链 rollup 与 WARNING。

## Impact

- 代码：`core/code_review.py`（准入谓词、配置解析、`upsert_findings` 过滤与相似合并、`ingest-stats.json`、`read_progress`）、`core/config.py`（新键读取器与回退）、`core/agent_runner/maintenance_runs.py`（对照文件生成/清理、入账统计落盘、run_metrics 透传）、`core/code_fix.py`（卫生扫描与 rollup 字段）、`core/dashboard/data/config_admin.py`（缺省/合并/校验）、`core/dashboard/data/code_review.py`（读侧透出）、`core/dashboard/static/src/services/dashboard.ts` + `pages/settings/components/QualityPanel.tsx` + `pages/projects/components/QualityTab.tsx` + locales（新键控件、入账统计行）、`.fenix/config.template.yaml`、`agents/code-review.md`、`agents/code-fix.md`。
- 台账兼容：存量 open 条目（任何严重度）照常走既有修复；无迁移。`upsert_findings` 返回值新增 `skipped_admission` / `merged_similar` 键，既有键不变。
- 与 severity 门限（`severity_batch_gate_enabled`，现关）正交：准入门管「什么进台账」，门限管「进台账的什么当天修」。
- 预期：按近 30 夜数据，入账从 ~126/夜降到 ~22/夜（保留 100% major+），修复触碰文件从 ~84/夜降到 ~19/夜。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/reference/09-config.md
  - docs/help/guides/07-governance-safeguards.md
  - docs/help/guides/08-dashboard.md
knowledge_pages:
  - spec/knowledge/index.md
  - spec/knowledge/domains/code-review-lane/_domain.md
  - spec/knowledge/domains/code-review-lane/code-review-items.md
  - spec/knowledge/domains/code-review-lane/code-review-agent.md
  - spec/knowledge/domains/code-fix-lane/code-fix-agent.md
  - spec/knowledge/domains/code-fix-lane/code-fix-lane.md
  - spec/knowledge/domains/code-fix-lane/codefix-digest-cost-metrics.md
no_impact: ""
```
