# 设计

## 注册表现状（评审实测，勿重构）

`evo-provider-failure-selfheal-signatures` 已交付可选匹配键 schema：条目不变量 `{name, component, consumer, message_prefix?, message_contains?}`；`component` 等值恒为必要维度；`message_prefix` 与 `message_contains`（子串列表，列表内全命中 AND）均为可选键（core/admin_monitor.py:236-303，匹配函数 :305-326）。本 SPEC **只追加条目**，不改 schema、不改 `_match_selfheal_signature` 分派、不迁移既有 12 条条目。

## 新增条目（2 条）

1. code-fix 全候选冷却/链不可用（对应 11-27 指纹 2bfb500f）：
   - 出点：core/code_fix.py:8222 `self._log("error", f"code-fix run 失败（run {run_id}）: {result.error}")`，组件名 `"code-fix"`（`CodeFixOrchestrator._log`，core/code_fix.py:4758-4764）。
   - 原文骨架：`code-fix run 失败（run code-fix-<ts>）: [model-chain-unavailable] 车道 code-fix（spec=...）链上全部 N 个候选处于冷却/不可用（未启动进程）`——不含「0 rounds」，只含 marker。
   - 条目：`component="code-fix"`, `message_contains=[MODEL_CHAIN_UNAVAILABLE_MARKER]`。
   - marker 单源：`from core.agent_runner.provider_circuit import MODEL_CHAIN_UNAVAILABLE_MARKER`（常量定义 :166）。import 安全性实测：admin_monitor 模块加载时经 :96-100 的 `core.agent_runner.liveness` 导入已拉入 `core.agent_runner` 包与 provider_circuit，无新增导入环；该处即以 try/except 兜底加载顺序异常，本 import 沿用同款防御即可（兜底取 None 时该条目跳过登记，fail-closed 回到现状升级）。
2. evo 产物缺失 0-rounds 死（对应 11-28 指纹 5035139b）：
   - 出点：fenixd.py:6698 `self.logger.error("fenixd", f"自进化分析 run {run_id} 失败（水位不推进）: {reason}")`，组件名 `"fenixd"`（不是 "evo"——实测原文 component 字段即 Fenix Harness）。
   - 原文骨架：`自进化分析 run evo-<ts> 失败（水位不推进）: 产物文件未写出: ...（CLI 退出异常: claude CLI failed: ... | latency: run evo-<ts>: 0 rounds（无 API 往返样本））`——无 Provider 标记。
   - 条目：`component="fenixd"`, `message_contains=["产物文件未写出", "0 rounds（无 API 往返样本）"]`。
   - marker 选择：必须用完整稳定文案「0 rounds（无 API 往返样本）」（core/agent_runner/latency.py:275 生成形态）；**禁用裸 `"0 rounds"`**——`10 rounds` / `20 rounds` / `100 rounds` 均包含该子串，会把 rounds>0 的真实失败误豁免。
   - 「产物文件未写出」来自 core/evolution.py:3258 ContractError，经 core/agent_runner/maintenance_runs.py 收尾段拼接进 reason；与「0 rounds」AND 才命中。

## 应用点与审计

- 豁免应用点维持升级判定前过滤（core/admin_monitor.py:6506-6524，`_detect_daemon_errors` 逐指纹循环内 `last_err[fp]` 持原文）：新条目走既有 `message_contains` 分派，命中后递增既有审计计数（`get_selfheal_exempt_hit_counts`）并落 INFO 留痕，ERROR 日志行原样保留。
- 条目 `consumer` 注明自愈消费者：
  - code-fix 条目：provider 切换冷却窗（`PROVIDER_SWITCH_COOLDOWN_SECONDS=300`，core/agent_runner/provider_circuit.py:45）过期后候选环回退重派命中下一候选；code-fix 编排链重投递由 core/code_fix.py:6141 `_resubmit` 承接。
  - evo 条目：水位不推进 → 下一自进化检查点自动重试（fenixd.py:6695-6701 `_evolution_worker`）。
  - **不得**再引用 `core/agent_runner/result_gate.py:437-449` 的冷却信封作为本族消费者——该段是 429 `ratelimit_redispatch` / API 停滞 `stall_redispatch` 意图（code-review/code-fix 的 429/停滞路径），与本族「链耗尽/0-rounds」无 429 意图的形态不对应。

## 指纹归一化注意

- 指纹=sha1(component+归一化 message)（core/admin_monitor.py:893-899）；`_STANDALONE_NUMBER_RE` 将 run id 内嵌数字段（`code-fix-1795811476`、`evo-1795890520`、`out-evo-...json`）归一为 `#`，故跨 run 同形 ERROR 聚为同指纹。
- 匹配输入是归一化前的原始 message（`last_err` 存原文），marker 子串不受归一化影响。

## 风险

- 条目顺序与并发共存：新条目追加在既有 provider 族 10 条之后即可；对同时含「0 rounds + provider 标记 + model-chain-unavailable」的消息，新旧条目均返回豁免，结论一致，无行为冲突。
- code-fix 条目仅以 marker 锚定，较既有 provider 族「双 marker」更宽：11-27 实证该形态确为链耗尽自愈留痕（marker 仅由候选环耗尽/链分配失效路径注入），属本 SPEC 目标形态；真实产品缺陷失败（有 rounds、无 marker）不受影响。
- evo 条目以双 marker AND 收窄；真契约失败若带 rounds>0 不出现「0 rounds」文案，仍正常升级。
- 不改升级判据本体与阈值，回归面收敛在新增条目；匹配函数与既有条目零改动。
