## Deliverables

```yaml
- path: core/alert_lifecycle.py
  kind: modify
- path: tests/test_alert_supersede.py
  kind: modify
```

## 1. 注册表扩容

- [ ] 1.1 core/alert_lifecycle.py（_SIGNAL_CONDITIONS，现 :147-174）：把 env_fix_receipt_unverified 注册为 terminal-only 族条件（复用 spec_delivered_adjudicated，终态集 done/pushed/archived），并同步扩进 BACKFILL_SIGNAL_TYPES（现 :91-95）供存量无 trigger 条目回填；spec=None 的孤儿处置收敛升级族不注册。

## 2. 测试

- [ ] 2.1 tests/test_alert_supersede.py：新增用例——诉求 SPEC done 后该类型告警自动收口且留痕（handled_by=auto-resolve）；SPEC 在途态不收口；spec=None 收敛升级不收口；BACKFILL 路径对存量无 trigger 记录按同条件收口；backfill=False 的常规巡检轮对无 trigger 存量条目不收口（回填一次性语义负例锚，守护 design D2 时机口径）；既有九类注册条目评估结果不回归。