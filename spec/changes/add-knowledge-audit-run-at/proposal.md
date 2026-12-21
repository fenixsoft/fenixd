## Why

知识审计（`knowledge_daily_check`）没有触发时点：自然日防重 `last_audit_date != today` 一过午夜就满足，于是它在前一个 300 秒检查点（约 00:01）起跑，与自省（00:00）、代码审查（缺省 00:30）、知识蒸馏同挤一个网关窗口。12-21 夜的 429 风暴正是这个窗口的产物。把审计缺省挪到 04:00：此时审查与修复链基本收尾，审计（含机械自修写知识页）也不会与蒸馏 / 审查抢同一批文件。

（时点口径注记：上文 00:00 / 00:30 为**本项目生效值**——自省由 `.fenix/config.yaml` 显式配置 `run_at: 00:00`；代码缺省是 `admin.self_review.run_at` 缺省 02:00（`SELF_REVIEW_DEFAULT_RUN_AT`，且 enabled 缺省 false），代码审查缺省公式＝自省生效值 + 30 分钟（fix-review-429-storm-and-run-at-default 已合入），非固定 00:30。挪 04:00 对两种口径都错开：缺省用户 02:00 / 02:30 起跑，本项目 00:00 / 00:30 起跑。）

## What Changes

- 新配置键 `knowledge.audit_run_at`（本地时间 HH:MM，缺省 **`04:00`**；非法值回退缺省并留痕）。
- `knowledge_daily_check` 的体检段增时点门：自然日防重之外，还须本地时刻 ≥ 生效时点才执行；未到时点不落日戳、静默跳过，到点后的第一个检查点执行。仲裁清单消费段（每检查点独立执行）不受影响。
- `.fenix/config.template.yaml` 与配置参考同步说明。设置页不新增控件（非目标）。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `knowledge-audit`: 新增「审计触发时点」要求（配置键、缺省 04:00、时点门与自然日防重叠加、非法回退）。

## Impact

- 代码：`core/config.py`（`get_knowledge_lane_config` 增 `audit_run_at`）、`core/knowledge_audit.py`（`knowledge_daily_check` 时点门）、`.fenix/config.template.yaml`、测试、配置参考。
- 行为：缺省用户的审计从 ~00:01 挪到 ~04:00；显式配置不受影响；同自然日仍只跑一次。
- 非目标：不改蒸馏 / 自省时点；不加设置页控件；不改审计内容。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/reference/09-config.md
knowledge_pages:
  - spec/knowledge/domains/knowledge-atlas/knowledge-audit.md
no_impact: ""
```
