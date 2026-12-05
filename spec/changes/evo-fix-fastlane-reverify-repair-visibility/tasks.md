## Deliverables

```yaml
- path: core/pm_engine/verification/fastlane.py
  kind: modify
- path: core/pm_engine/verification/pipeline.py
  kind: modify
- path: core/pm_engine/verification/serving.py
  kind: modify
- path: core/agent_runner/runner.py
  kind: modify
- path: tests/test_fastlane_reverify_repair_visibility.py
  kind: new
- path: docs/help/guides/05-verification.md
  kind: modify
- path: spec/knowledge/domains/code-fix-lane/minor-defect-fastlane.md
  kind: modify
- path: spec/knowledge/domains/verdict-adjudication/verdict-failure-passthrough.md
  kind: modify
```

## 1. 落地校验

- [x] 1.1 core/pm_engine/verification/pipeline.py：_execute_stage2 执行根决策（约 :3796-3831）扩展——本轮受理上下文带修复分支且 fastlane 台账 status=fixed 时，纯 web/api 集与 cli 快照的子集重验执行根改指向修复分支构建实例（复用既有 serving-worktree 决策路），不再落 main-tree/HEAD 快照
- [x] 1.2 core/pm_engine/verification/fastlane.py：修复 worktree 清理时序——fastlane 成功后的清理延迟至受理重验终态之后（现重验前约 47 秒已 cleanup），保证重验窗口内修复分支实例可达；重验完成后清理照常回收
- [x] 1.3 core/pm_engine/verification/fastlane.py：子集重验败时对账「修复分支合回状态 vs 执行根可见性」（git merge-base --is-ancestor）——分支存在、台账 status=fixed 且修复提交不在执行根可见域时判「受理重验空转」：不计入升级闸门连败计数、不触发升级冻结，记诊断信号并顺延（对齐 PREFLIGHT_DEFERRED 形态）
- [x] 1.4 core/pm_engine/verification/pipeline.py：cli 快照基线同步——修复分支在场时快照改从修复分支切，消除 cli 子集对分支修复的同类盲区

## 2. 测试

- [x] 2.1 tests/test_fastlane_reverify_repair_visibility.py：覆盖——修复分支在场且未合回时执行根指向修复实例、重验能观察到修复效果；修复不可见（分支被清理且未合回、执行根 main）时重验败记「受理重验空转」不计升级连败
- [x] 2.2 tests/test_fastlane_reverify_repair_visibility.py：清理时序——延迟清理后重验窗口内实例可达、重验终态后清理照常回收；无修复分支（台账无 fixed）时执行根与升级计数行为与现状完全一致

## 3. 文档同步

- [x] 3.1 docs/help/guides/05-verification.md：fastlane 段机制描述补两处口径——子集重验执行根在修复分支在场时改指向修复分支构建实例（不再落 main-tree/HEAD 快照）；修复不可见时记「受理重验空转」止损形态（不计入升级闸门连败、不触发升级冻结）
- [x] 3.2 spec/knowledge/domains/code-fix-lane/minor-defect-fastlane.md：「子集重验与回落」节补执行根含修复分支与「受理重验空转」止损条目
- [x] 3.3 spec/knowledge/domains/verdict-adjudication/verdict-failure-passthrough.md：fail_history 与升级闸门计数口径补「受理重验空转」豁免形态（该形态不追加失败条目、不计 fail_rounds）