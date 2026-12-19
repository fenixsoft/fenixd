## Why

`narrow-review-fix-loop` 落地后的首夜（2026-12-19）暴露两处缺陷：

1. **续审快照核销吞掉主 run 刚入账的条目。** 主 run `code-review-1797609703` 覆盖缺口 36/422 降格 partial，锚驱动续审 `code-review-1797616407` 在 19 分钟后跑完 36 个剩余文件；覆盖完整性门按重派链累计判定为「全覆盖」解锁核销，但 `resolve_snapshot` 的观测集只含续审 run 自己的 17 条发现，于是主 run 19 分钟前入账、尚未来得及进修复链的 28 条 open（含 6 条 major、1 条 security）被当成「本轮未再观测」整体置为 `resolved`（`snapshot_closed`）。观测集与覆盖门口径不一致：覆盖按链累计、观测不按链累计。
2. **相似命中终态条目时合并吞掉修复引入的回归。** `core/deliverables.py` 条目 `26c26c2585ec`（12-10 发现并修复「未检查 append 返回值」）在 12-19 被以相似措辞再报出，内容却是修复本身引入的新缺陷（判空恒为真、每次成功登记都误报拒写并返回 None）。按现行规则「终态不重开、计 recurrence_count」，新发现被合并为别名，没有进入修复池，缺陷仍在主树上。

## What Changes

- **快照核销观测集跨重派链累计**：携带 `redispatch_of` 的续审 / 重派 run 在收尾核销前，观测集 = 本 run 发现 ∪ 链上其余 run（以链根为入参展开 `redispatch_chain_run_ids`，除本 run 外全部 run）的产物行（经 `read_review_out_rows`），与覆盖完整性门的链累计口径对齐。
- **链内新入账条目保护带**：`resolve_snapshot` 新增可选参数 `protect_first_seen_after`，`first_seen_at` 晚于该时刻的 open 条目 MUST NOT 被核销（视为已观测）；调用方传链根 run 的 `requested_at`。即使观测集累计失败（产物缺失）也不会把本链自己入账的条目关掉。
- **终态相似命中改为新建条目**：`upsert_findings` 相似命中 `resolved` / `ignored` 条目时 MUST NOT 合并为别名，MUST 插入新条目（`status=open`）并写 `recurrence_of: <既有 item_id>`，同时既有条目 `recurrence_count += 1`；命中 `open` / `in_spec` 条目仍按现行规则合并（刷展示字段 + `alias_titles`）。精确指纹命中终态条目沿既有分支不变，但同样递增 `recurrence_count`。返回值新增 `recurrence_opened`。
- **读侧**：`recurrence_of` 随行透传；项目页「质量」问题表对带 `recurrence_of` 的条目显示「复发自 <item_id>」标签。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `code-review-items`: 「全仓快照核销」要求补齐现行有效口径（scheduled 全仓档资格、覆盖完整性门跨重派链累计、pending-writeoff 锚）并新增观测集跨链累计与链内新入账保护带；「指纹去重」要求把终态相似命中从「合并为别名」改为「新建条目 + `recurrence_of`」。

## Impact

- 代码：`core/code_review.py`（`resolve_snapshot` 保护带、`upsert_findings` 终态分支、`recurrence_of` 字段）、`core/agent_runner/maintenance_runs.py`（续审 / 重派路径观测集按链累计、传保护时刻）、`core/dashboard/data/code_review.py`（透传）、`core/dashboard/static/src/services/dashboard.ts` + `pages/projects/components/QualityTab.tsx` + locales（复发标签）。
- 台账兼容：新增可选字段 `recurrence_of`（只在终态相似命中时写入）；存量条目零迁移。已按人工重开处理的 28 条不受影响。
- 非目标：不改覆盖完整性门判定、不改锚驱动续审的派发节拍、不改精确指纹分支的合并语义、不追溯重判历史 `snapshot_closed` 条目（已人工重开本次 28 条）。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/08-dashboard.md
knowledge_pages:
  - spec/knowledge/domains/code-review-lane/code-review-items.md
  - spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md
no_impact: ""
```
