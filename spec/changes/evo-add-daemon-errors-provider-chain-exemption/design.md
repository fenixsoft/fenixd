# 设计

## 注册表结构扩展（core/admin_monitor.py）

- SELF_HEAL_ERROR_SIGNATURES（:239-271）条目从 (component, message 前缀) 扩展为携带匹配模式的结构（prefix/contains/marker_all），_match_selfheal_signature（:274-286）按模式分派；既有 2 条迁移为显式 prefix 形态保持行为等价。
- 新增条目：①(component=code-fix 等运行组件, contains=MODEL_CHAIN_UNAVAILABLE_MARKER)——marker 从 core/agent_runner/provider_circuit.py:161 import，禁止复制字面量；②(component=evo, marker_all=(「产物文件未写出」, 「0 rounds」))——AND 组合收窄，单标记不豁免。

## 应用点与审计

- 豁免应用点维持升级判定前过滤（约 :6487-6512），豁免命中递增既有审计计数并留日志；条目注释注明自愈消费者是 provider 冷却过期加重派（core/agent_runner/result_gate.py:437-449 冷却信封+max_redispatches）。

## 指纹归一化注意

- 指纹=sha1(component+归一化 message)（:891-899），数字/UUID 归一化使不同 run id 同指纹——豁免在指纹簇层面生效，无需逐 run 处理。

## 风险

- contains 过宽风险由 evo 双 marker AND 收窄；code-fix 形态以 model-chain-unavailable 单 marker contains 已足够窄（该 marker 由 provider_circuit 仅在链失败路径注入）。
- 不改升级判据本体与阈值，回归面收敛在匹配函数与注册表结构；既有签名迁移为等价形态，行为零变化。