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

- [x] 1.1 core/admin_monitor.py：在既有 `SELF_HEAL_ERROR_SIGNATURES`（约 :239-303，已含 `message_prefix`/`message_contains` 可选 schema 与 provider 族条目）追加两条条目，复用既有 schema，**不重构条目结构与匹配函数**：
  - ① `component="code-fix"`、`message_contains=[MODEL_CHAIN_UNAVAILABLE_MARKER]`——marker 单源 import 自 core/agent_runner/provider_circuit.py:166 的 `MODEL_CHAIN_UNAVAILABLE_MARKER`（admin_monitor.py:96-100 已有同包模块级 try/except import 先例；import 失败兜底跳过该条目登记，不回退双写字面量）；
  - ② `component="fenixd"`、`message_contains=["产物文件未写出", "0 rounds（无 API 往返样本）"]`（组件确为 Fenix Harness，出点 fenixd.py:6698）；MUST 用完整文案「0 rounds（无 API 往返样本）」，禁用裸 `"0 rounds"`（`10 rounds`/`20 rounds`/`100 rounds` 含该子串会误豁免）；
  - 两条目 `consumer` 分别注明：provider 切换冷却 300s 过期后候选环回退重派（core/agent_runner/provider_circuit.py:45；code-fix 编排链 core/code_fix.py:6141 `_resubmit`）；evo 水位不推进 → 下一自进化检查点重试（fenixd.py:6695-6701）。不得引用 result_gate.py:437-449 的 429/停滞冷却信封作本族消费者。
- [x] 1.2 core/admin_monitor.py：确认既有 `_match_selfheal_signature`（:305-326）的 `component` 等值 + 可选 `message_contains` AND 分派可直接覆盖新条目（预期零代码改动）；核对豁免应用点（:6506-6524）对新条目同样递增审计计数并落 INFO 留痕，ERROR 行原样保留；既有 12 条条目行为回归不变。
- [x] 1.3 spec/knowledge/domains/admin-ops/admin-monitor.md：注册表条目清单与消费语义更新——**当前页仍写「现行注册两个签名」且未登记 provider 族，已滞后**；同步为现行全集（wip/promotion 两条 + provider 族 10 条 + 本 SPEC 两条），写明 marker 匹配语义与各自自愈消费者。（注：工作树页面 rev=3 已先行蒸馏 provider 族 10 条，任务书快照滞后——本轮在其上补全本 SPEC 两条与现行全集 14 条口径，rev bump 4）

## 2. 测试

- [x] 2.1 tests/test_daemon_errors_selfheal_exemption.py：新增覆盖——
  ① 11-27 实测原文（component=code-fix，仅 `[model-chain-unavailable]`、无「0 rounds」）同指纹重复 ERROR 不升级；
  ② 11-28 实测原文（component=Fenix Harness，`产物文件未写出` + `0 rounds（无 API 往返样本）`、无 provider 标记）不升级；
  ③ 防过宽负例：evo 真契约失败（`产物文件未写出` 但有 API 往返样本 / rounds>0）仍升级；裸 `"10 rounds"` 文案不得被 evo 条目豁免；
  ④ 既有 WIP 重叠族、promotion lint 族、provider 族既有 10 条条目语义不回归。
