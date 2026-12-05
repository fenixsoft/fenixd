# 能力规格：daemon_errors 升级面自愈豁免注册表（admin-monitor）

## R1 provider 链失败豁免签名族

- daemon_errors 升级面在评估升级前，对命中 provider 链失败签名族的错误指纹跳过升级（与既有两条签名族同机制、同注册表）。
- 签名族覆盖两形态：①code-fix/通用形态——message 含 model-chain-unavailable marker（常量单源引用 provider_circuit 的 MODEL_CHAIN_UNAVAILABLE_MARKER）；②evo 形态——message 同时含「产物文件未写出」与「0 rounds」两标记（AND 组合收窄）。

## R2 匹配语义扩展

- SELF_HEAL_ERROR_SIGNATURES 条目支持匹配模式声明（prefix 前缀/contains 包含/marker 组合），既有条目迁移为显式 prefix 形态、行为等价。
- marker 字面量禁止在注册表内双写，一律单源 import。

## R3 审计与文档

- 豁免命中保留审计计数/日志可见性；注册表条目注明自愈消费者（provider 冷却过期加重派）。
- admin-monitor 能力页注册表清单与消费语义同步更新。

## 验收

- A1：构造同指纹 provider 链失败 ERROR 两次 → 不产生 critical 升级告警；
- A2：构造 evo 真契约失败（有 API 往返样本）→ 仍升级；
- A3：既有 WIP 重叠族与 promotion lint 族行为不变。