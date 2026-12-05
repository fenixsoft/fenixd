## Deliverables

```yaml
- path: core/code_fix.py
  kind: modify
- path: tests/test_code_fix_no_test_system_exemption.py
  kind: new
```

## 1. 守卫豁免口

- [ ] 1.1 core/code_fix.py（regression 守卫分支，现 :6031）：新增无测试体系四探针 helper（package.json 非空 scripts.test / pyproject.toml 或 requirements*.txt 含 pytest 痕迹 / go.mod / pom.xml，文件清单对齐 regression_routes.py:367 autodraft）；regression is None 且四探针全否时跳过写信号与 blocked，write_progress(running=False, phase="idle", reason="no_test_system", current=人类可读说明) + INFO 日志，并以独立 return 提前退出检查点（MUST NOT 进入投递路径——下游 run_regression 需要 RegressionSpec）；任一探针命中保持现有 fail-closed 发信号行为。

## 2. 测试

- [ ] 2.1 tests/test_code_fix_no_test_system_exemption.py：覆盖——无测试体系夹具项目不发信号、progress 记 no_test_system 且 checkpoint 不派批（running=False、不调 run_batch）；仅 requirements*.txt 声明 pytest 的夹具项目缺 regression 段仍发信号；带 package.json test script 的夹具项目缺 regression 段仍发信号；regression 段存在时行为不变；verify_contract_missing 等其他 blocked 路径不受豁免影响。