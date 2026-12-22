# 能力规格：daemon_errors 升级面自愈豁免注册表（admin-monitor）

## R1 provider 链失败豁免签名族

- daemon_errors 升级面在评估升级前，对命中 provider 链失败签名族的错误指纹跳过升级（与既有签名同机制、同注册表）。
- 签名族补充两形态（对应两起实测误报）：
  1. code-fix 全候选冷却/链不可用：`component="code-fix"`，message 含 `MODEL_CHAIN_UNAVAILABLE_MARKER`（常量单源引用 core/agent_runner/provider_circuit.py:166，禁止新增条目内双写字面量）；
  2. evo 产物缺失 0-rounds 死：`component="fenixd"`，message 同时含「产物文件未写出」与完整稳定文案「0 rounds（无 API 往返样本）」（AND 组合收窄；不得以裸 `"0 rounds"` 作锚，避免误命中 `10 rounds`/`20 rounds`/`100 rounds`）。

## R2 匹配语义复用（不重构）

- 新条目 SHALL 复用既有 `SELF_HEAL_ERROR_SIGNATURES` 的 `component` 等值 + 可选 `message_prefix` / `message_contains`（子串列表 AND）schema；本 SPEC MUST NOT 重构条目结构、匹配函数分派或迁移既有条目。
- marker 字面量禁止在本 SPEC 新增条目内双写，一律单源 import（导入失败兜底跳过该条目登记，回到现状升级方向）。

## R3 审计与文档

- 豁免命中保留审计计数（`get_selfheal_exempt_hit_counts`）/日志可见性；注册表条目注明自愈消费者（code-fix：provider 切换冷却 300s 过期后候选环回退重派；evo：水位不推进 → 下一自进化检查点重试）。
- admin-monitor 能力页注册表清单与消费语义同步更新为现行全集（含既有 provider 族与本次新增两条）。

## 验收

- A1：构造 11-27 实测形态（component=code-fix，仅 `[model-chain-unavailable]`、无「0 rounds」）同指纹重复 ERROR 两次 → 不产生 critical 升级告警；
- A2：构造 11-28 实测形态（component=Fenix Harness，`产物文件未写出` + `0 rounds（无 API 往返样本）`、无 provider 标记）同指纹重复 ERROR 两次 → 不产生 critical 升级告警；
- A3：构造 evo 真契约失败（有 API 往返样本 / rounds>0），或仅含 `10 rounds` 文案 → 仍升级（防过宽）；
- A4：既有 WIP 重叠族、promotion lint 族与 provider 族既有 10 条条目行为不变。
