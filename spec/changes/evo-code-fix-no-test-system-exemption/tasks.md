## Deliverables

```yaml
- path: core/code_fix.py
  kind: modify
- path: tests/test_code_fix_no_test_system_exemption.py
  kind: new
```

## 1. 守卫豁免口

- [ ] 1.1 core/code_fix.py（regression 守卫分支，现 :5951）：新增无测试体系四探针 helper（package.json scripts.test / pyproject.toml pytest 痕迹 / go.mod / pom.xml，口径对齐 regression_routes.py:365-369 autodraft 清单）；regression is None 且四探针全否时跳过写信号与 blocked，progress 记 reason=no_test_system 并 INFO 日志收尾；任一探针命中保持现有 fail-closed 发信号行为。

## 2. 测试

- [ ] 2.1 tests/test_code_fix_no_test_system_exemption.py：覆盖——无测试体系夹具项目不发信号且 progress 记 no_test_system；带 package.json test script 的夹具项目缺 regression 段仍发信号；regression 段存在时行为不变；verify_contract_missing 等其他 blocked 路径不受豁免影响。