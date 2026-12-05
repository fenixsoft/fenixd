## Deliverables

```yaml
- path: core/pm_engine/family.py
  kind: modify
- path: tests/test_freeze_inflight_repair_mutex.py
  kind: new
- path: docs/help/guides/05-verification.md
  kind: modify
- path: spec/knowledge/domains/code-fix-lane/inplace-bug-repair.md
  kind: modify
```

## 1. 落地校验

- [x] 1.1 core/pm_engine/family.py：升级闸门冻结分支（fail_rounds≥3 落地段，_prewrite_guard 三查之后）新增在飞修复检查——按 spec 查 impl 车道（bug-found 打回链 impl run）与 code-fix 车道（fastlane run）在飞状态（活子进程树/worktree 活跃判定，不用 active_runs 计数）；任一在飞则本扫描周期不落地冻结、留痕「升级冻结顺延」并计 spec 级顺延轮次
- [x] 1.2 core/pm_engine/family.py：顺延上限——连续顺延 ≥2 个扫描周期后照常落地冻结，error 追加「在飞修复等待超限」；在飞 run 到达终态（失败/超时/成功）后下一周期恢复照常判定
- [x] 1.3 顺延期间日志与告警面板留痕（spec 级顺延轮次字段），保证升级等待对 dashboard 可观测

## 2. 测试

- [x] 2.1 tests/test_freeze_inflight_repair_mutex.py：覆盖——在飞 impl run 时冻结顺延且在飞子进程不被击杀；在飞 run 终态失败后下一周期冻结正常落地；连续顺延超限后强制落地并带「等待超限」标注；无在飞 run 时行为与现状完全一致
- [x] 2.2 tests/test_freeze_inflight_repair_mutex.py：双车道形态覆盖——fastlane code-fix run 在飞与 bug-found 打回链 impl run 在飞两种形态均触发顺延

## 3. 文档同步

- [x] 3.1 docs/help/guides/05-verification.md：「修复循环三轮熔断」段与 infra 豁免段的冻结机制描述补升级冻结落地新语义——冻结落地前检查 impl 车道（bug-found 打回链）与 code-fix 车道（fastlane）在飞修复 run，任一在飞则本扫描周期顺延落地（连续顺延 ≥2 周期强制落地并带「等待超限」标注）
- [x] 3.2 spec/knowledge/domains/code-fix-lane/inplace-bug-repair.md：「失败轮数升级闸门」条目补记在飞检查行为——闸门从「达阈值 3 即置 blocked」扩展为「达阈值且无在飞修复 run 才落地，否则顺延（上限 2 周期）」