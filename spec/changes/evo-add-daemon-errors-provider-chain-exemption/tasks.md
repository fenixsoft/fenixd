## Deliverables

```yaml
- path: core/admin_monitor.py
  kind: modify
- path: tests/test_daemon_errors_selfheal_exemption.py
  kind: modify
- path: spec/knowledge/domains/admin-ops/admin-monitor.md
  kind: modify
```

## 1. 豁免注册表补全 provider 链失败签名族

- [ ] 1.1 core/admin_monitor.py：SELF_HEAL_ERROR_SIGNATURES（约 :239-271）追加 provider 链失败签名族条目，并把条目结构扩展为支持匹配模式声明（prefix/contains/marker 组合）；model-chain-unavailable marker 单源 import 自 core/agent_runner/provider_circuit.py 的 MODEL_CHAIN_UNAVAILABLE_MARKER（禁止双写字面量）；evo 形态以「产物文件未写出」+「0 rounds」双 marker AND 组合收窄；既有两条签名迁移为显式 prefix 形态保持行为等价
- [ ] 1.2 core/admin_monitor.py：_match_selfheal_signature（约 :274-286）按模式分派匹配；豁免命中路径注明自愈消费者（provider 冷却过期加重派，core/agent_runner/result_gate.py 冷却信封）并保留既有审计计数与日志可见性
- [ ] 1.3 spec/knowledge/domains/admin-ops/admin-monitor.md：注册表条目清单与消费语义更新（新增 provider 链失败族、marker 匹配语义、自愈消费者说明）

## 2. 测试

- [ ] 2.1 tests/test_daemon_errors_selfheal_exemption.py：覆盖①code-fix/model-chain-unavailable 形态同指纹重复 ERROR 不升级 critical ②evo「产物文件未写出+0 rounds」形态不升级 ③evo 真契约失败（有 API 往返样本）仍升级的防过宽用例 ④既有 WIP 重叠族与 promotion lint 族语义不回归