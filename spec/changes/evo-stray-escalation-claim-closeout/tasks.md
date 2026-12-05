## Deliverables

```yaml
- path: core/worktree_manager/stray_wip.py
  kind: modify
- path: core/admin_store.py
  kind: modify
- path: tests/test_stray_wip_escalation_claim_closeout.py
  kind: new
```

## 1. 升级条目纳入认领核销

- [x] 1.1 core/worktree_manager/stray_wip.py：_claim_reconcile_locked 追加 escalation 扫描段——对 maintree_stray_wip_stale 族 kind=escalation 记录复用 evidence 文件集回提取器取得指纹文件集，检测全部被 main 基线后新提交覆盖且工作区 clean 时核销（handled=True、handled_by=auto-resolve-claim-escalation、resolve_note 附认领提交 SHA 与「标的物已消解」注记）；回提取结果按条目 id 进程内缓存，失败不缓存。
- [x] 1.2 core/admin_store.py：escalation 条目核销写回路径与存量回填——旧形态升级条目按 evidence 回提取参与同一探测，回提取失败/部分入库/非 git 仓库一律保守跳过，孤儿 fail-closed 升级语义零变化。写回 MUST 跳过 handled=True 条目（人工/既有处置记录不可覆盖，与 auto_resolve_claim 同款守卫）；核销署名 auto-resolve-claim-escalation 须以具名常量落 admin_store.py（对齐 CLAIM_RESOLVE_BY 常量族「判定单源、禁止字面量散布」纪律）。

## 2. 测试

- [ ] 2.1 tests/test_stray_wip_escalation_claim_closeout.py：覆盖五类用例——文件集全部入库即核销并回填 SHA；部分入库不核销且升级节奏不变；evidence 回提取失败保守跳过；孤儿处置组升级（无文件集）不受影响；已 handled 条目（人工处置在先）不覆写。