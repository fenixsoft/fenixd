# Proposal: fix-fastlane-reverify-repair-visibility

## Why

fastlane 轻量修复路线的受理重验（子集重验）对分支内修复结构性不可见：修复落在修复分支，子集重验执行根却是 main 树——修复永远无法被框架自己的受理重验看到，子集重验必败回落整轮，叠加升级闸门可把已修复的 spec 冻结误杀。2026-12-03 expand-help-docs-coverage-ux 单次事件完整损失链：

- fastlane 修复 run 161 turns/$13.76 产出修复（分支 fenix/expand-help-docs-coverage-ux-1796273905，tip 5adb2e025，修复提交 b66f2afc6+4c996988c，git merge-base 核实均不在 main）→ 受理重验跑在 main-tree（05:26:53.622「执行根: main-tree（纯 web/api 集或快照不适用，不隔离）」）必败（1 场景 5.58s 再败）→ 回落整轮（05:26:59.383 path=full-round）→ 升级闸门第 3 轮冻结（05:26:59.654）→ 终止在飞 impl run（149 turns frozen-terminated）→ judge 重跑烧至上限（_judge_real_dispatches:5/5）→ 3 个下游 spec 级联阻塞 → 3 个 arbiter run 恢复。最终 main 收的是另一分支 1796278472 的不同修法（6e954d752），fastlane 修复整体作废。
- 根因（已回源核实）：core/pm_engine/verification/fastlane.py:617 subset_reverify → :656 直调 pipeline._execute_stage2，全链零 git 合回动作（唯一 merge 系 :440 merge_subset_report 报告合并）；执行根决策 pipeline.py:3831 纯 web/api 集落 main-tree；且缺口面比纯 web 更大——pipeline.py:426-436 仅 cli 场景触发隔离，快照基线=git worktree add --detach HEAD，cli 子集同样看不到分支修复。
- 回落现象跨日 4 次：11-10×2、11-12 已有 fastlane 子集重验→full-round 回落先例（当时快照基线 HEAD 同样不含分支修复，根因同型），12-03 首次完整损失链暴露。

## What Changes

- **执行根含修复**：受理重验时若本轮存在已受理修复（fastlane 台账 status=fixed）且修复分支可见，子集重验执行根改指向修复分支的构建实例（复用 pipeline.py:3796-3801 既有 serving-worktree 决策路），纯 web/api 集与 cli 快照同样受益；配套解决 fastlane worktree 在重验前约 47 秒已被清理的时序（延迟清理至重验终态后）。
- **空转止损**：子集重验败时先对账「修复分支合回状态 vs 执行根可见性」（git merge-base --is-ancestor）——分支存在、台账 status=fixed 但修复提交不在执行根可见域时，判「受理重验空转」：不计入升级闸门连败计数、不触发升级冻结，记诊断信号并顺延（对齐 PREFLIGHT_DEFERRED infra 顺延形态）。

## Capabilities

### fastlane-reverify-repair-visibility

见 specs/fastlane-reverify-repair-visibility/spec.md。

## Impact

- core/pm_engine/verification/fastlane.py（worktree 清理时序 + 空转对账）
- core/pm_engine/verification/pipeline.py（_execute_stage2 执行根决策扩展 + 空转记账）
- tests/test_fastlane_reverify_repair_visibility.py（新增）
- 不改变合回主线纪律（verified 后才合回）；不改变升级闸门判据本身（其与在飞修复的互斥由 add-freeze-inflight-repair-mutex 承接）；与 evo-add-repair-claim-fingerprint-gate 的受理指纹门互补——本 SPEC 保证其新鲜轮指纹来源真的包含修复。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/05-verification.md
knowledge_pages:
  - spec/knowledge/domains/code-fix-lane/minor-defect-fastlane.md
  - spec/knowledge/domains/verdict-adjudication/verdict-failure-passthrough.md
no_impact: null
```

- docs/help/guides/05-verification.md：fastlane 段（05-verification.md:131-139）需补执行根含修复分支与「受理重验空转」止损口径。
- spec/knowledge/domains/code-fix-lane/minor-defect-fastlane.md：「子集重验与回落」节需补执行根与空转止损条目。
- spec/knowledge/domains/verdict-adjudication/verdict-failure-passthrough.md：fail_history / 升级闸门计数口径（verdict-failure-passthrough.md:11-13）需补空转豁免形态（不追加失败条目、不计 fail_rounds）。