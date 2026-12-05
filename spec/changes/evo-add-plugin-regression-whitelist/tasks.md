## Deliverables

```yaml
- path: .fenix/verify.yaml
  kind: modify
```

## 1. 白名单补录

- [ ] 1.1 .fenix/verify.yaml prepare 段：补 fenix-dsh-session-grouper 的 install --frozen-lockfile --prefer-offline + run build 条目（与 39-41 行 session-advanced-search 条目同型）
- [ ] 1.2 .fenix/verify.yaml regression.cmd 段：补 fenix-dsh-session-advanced-search 与 fenix-dsh-session-grouper 的 install+test 条目（与 61-64 行 cc-import/bridge 条目同型）
- [ ] 1.3 .fenix/verify.yaml regression 段头：补收编一致性注记——prepare 新装配包必须同步注册 regression install+test 条目（对齐 fenixd 仓 core/verify_contract_template.yaml 收编一致性注记口径）

## 2. 校验

- [ ] 2.1 本地跑 verify_contract 检查器，确认 regression_coverage_gap 不再产出（prepare∩¬regression 为空）
- [ ] 2.2 以检查器解析输出与 verify.yaml 契约装载佐证新条目可被框架消费（回归轮执行由验证链车道负责，不在实现者交付范围）