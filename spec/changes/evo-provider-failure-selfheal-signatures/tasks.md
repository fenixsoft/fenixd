## Deliverables

```yaml
- path: core/admin_monitor.py
  kind: modify
- path: tests/test_daemon_errors_selfheal_exemption.py
  kind: modify
```

## 1. 匹配 schema 扩展

- [x] 1.1 core/admin_monitor.py：SELF_HEAL_ERROR_SIGNATURES 条目 schema 增加可选 message_contains 子串列表键（与 component 等值 AND、列表内全部子串命中才豁免），_match_selfheal_signature 追加相应检查；message_prefix 同转可选——条目缺该键跳过前缀检查（现实现 sig["message_prefix"] 直取键，缺键 KeyError 会打崩 _detect_daemon_errors 逐行匹配，新条目无前缀可锚须改 sig.get 缺省语义）；:233 附近 schema 注释同步更新；无新增键的既有条目（wip-overlap-precheck-escalate、promotion-lint-failed）行为回归不变。

## 2. provider 失败族签名注册

- [x] 2.1 core/admin_monitor.py：注册 provider 链失败签名族条目——按实测出错组件拆条（code-fix、Fenix Harness），message_contains 以 AND 锚定 core/agent_runner/latency.py:275 稳定文案「0 rounds（无 API 往返样本）」与 provider 标记子串（Insufficient Balance/402/429/unrecognized_model/model-chain-unavailable 按组件实测形态选取；裸数字 402/429 禁止单独作锚——匹配在归一化前原文上进行，run-id 内嵌 epoch 时间戳可撞相同数字段致假豁免，须带上下文 token 如「API Error 402」），consumer 注明 provider 冷却过期与候选环回退重派自愈；不使用宽「run 失败」前缀匹配（防整车道真实失败被一并豁免）。
- [x] 2.2 core/admin_monitor.py：确认豁免命中审计计数（INFO 留痕含签名名与累计序号）对新条目同样生效；rounds>0 或无 provider 标记的真实失败 ERROR 不命中新条目、仍正常升级。

## 3. 测试

- [x] 3.1 tests/test_daemon_errors_selfheal_exemption.py：覆盖①code-fix 组件「402 Insufficient Balance+0 rounds」形态 ERROR 不升级且日志行保留；②Fenix Harness 组件 unrecognized_model 形态不升级；③负例：rounds>0 的真实 run 失败 ERROR 仍正常升级（message_contains AND 防误豁免）；④既有两条签名（前缀匹配）回归行为不变；⑤message_contains 列表部分命中不豁免；⑥仅 component+message_contains（无 message_prefix 键）的新形态条目匹配不抛异常、双子串全命中才豁免（message_prefix 转可选的 sig.get 缺省语义回归）。