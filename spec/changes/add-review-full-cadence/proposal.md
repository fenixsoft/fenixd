## Why

`admin.code_review.scope` 已改为 `window`：周期审查只审自上次审查以来改动过的文件，一夜从 423 个文件降到几十个，成本与时长按比例下降。但 window 档有两个结构性缺口：① 只增不核销——修复链处理不了（`unfixable` / `needs_human`）或已被别的车道顺带修掉的 open 条目会一直挂在台账里；② 只做首轮提取——审查器对同一文件的提取是慢速的（每轮约 30%），改动后 1–7 天的涓流产出（12-20 夜 24 条里 18 条来自这类文件）在 window 档下要等下次改动才会被挖到。两者都需要一个周期性的全仓兜底，而现在只能靠人在项目页点「全库审查」。

## What Changes

- 新配置键 `admin.code_review.full_every_days`（正整数天，缺省 7；`0` 关闭；非法值回退缺省并告警）。`scope=window` 时，周期审查检查点按水位判定到期：`.fenix/code_review_state.json` 的 `last_full_run_at` 缺失或距今 ≥ N 个自然日，则本次 scheduled 审查改跑**全仓档**（`review_kind` 仍为 `scheduled`、`window_start=None`），从而享有既有的快照核销、覆盖缺口降格与早退即时接管；日志标注 `full_cadence_due`。`scope=full` 时该键无意义（本就全仓）。
- 水位 `last_full_run_at` 只在**全仓档 run 覆盖完整收尾**时写入（`manual_full`、scheduled 全仓档或其续审链达累计覆盖完整）；覆盖不完整不写水位，下一周期继续到期重试（受既有 `MAX_RESUME` 约束）。`manual_full` 成功同样写水位，等价于人工把兜底周期重新起算。
- 设置页「质量」代码质量卡在审查范围下拉下新增「全仓兜底周期（天）」数字框（`scope=window` 时可用），`config_admin` 缺省 / 合并 / 校验三处登记。

## Capabilities

### New Capabilities

- `review-full-cadence`: 周期审查全仓兜底周期——配置键与回退、到期判定改跑全仓档、全仓覆盖完整水位、设置页控件。

### Modified Capabilities

（无）

## Impact

- 代码：`core/config.py`（`get_code_review_config` 增 `full_every_days`）、`core/code_review.py`（`code_review_state.json` 增 `last_full_run_at` 读写）、`core/admin_monitor.py`（`_collect_code_review_checkpoint_manifest` 到期分流）、`core/agent_runner/maintenance_runs.py`（`run_code_review` 收尾段在快照核销解锁的同一判定点写水位）、`core/dashboard/data/config_admin.py`、`core/dashboard/static/src/services/dashboard.ts`、`pages/settings/components/QualityPanel.tsx`、locales、`.fenix/config.template.yaml`。
- 首夜行为：水位缺失 → 第一次 scheduled 审查即全仓（一次性），之后每 N 天一次。
- 非目标：不改 `scope` 两档语义、不改核销 / 覆盖缺口 / 早退接管逻辑、不做按文件龄期或按风险的自适应全仓。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/reference/09-config.md
  - docs/help/guides/08-dashboard.md
knowledge_pages:
  - spec/knowledge/index.md
  - spec/knowledge/domains/code-review-lane/_domain.md
  - spec/knowledge/domains/code-review-lane/code-review-agent.md
  - spec/knowledge/domains/code-review-lane/review-full-cadence.md
no_impact: ""
```
