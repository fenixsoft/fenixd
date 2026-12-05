# 提案：daemon_errors 升级面补全 provider 链失败豁免签名族

## 背景

daemon_errors 升级面（core/admin_monitor.py：同错误指纹 10 分钟窗口复现 2 次即升级 critical）在 2026-11-27、11-28 连续两窗把「provider 链失败」误判为 daemon 故障：

- 上窗告警 4139fed2e9fe（指纹 2bfb500f，11-27）；
- 本窗告警 3117413dbd5e（指纹 5035139b，2026-11-28T18:28:54Z，critical），文案「建议检查根因并重启 daemon」——彼时按建议重启会经启动清扫硬杀在飞复核 run（evo-1795890821）。真实死因是两个自进化 run 死于 deepseek 402（源 ERROR 均「0 rounds（无 API 往返样本）」），daemon 全程健康。

上窗已建议把「model-chain-unavailable 全链冷却」签名加入自愈豁免注册表，拖延一窗即再犯。

## 问题

1. 注册表已建成但范围不含 provider 链失败签名族：core/admin_monitor.py:239-271 SELF_HEAL_ERROR_SIGNATURES 仅 2 条（WIP 重叠族/promotion lint 族）。
2. 既有匹配函数（:274-286，component 等值+message 前缀）吃不下本族：code-fix 形态「code-fix run 失败（run {id}）: …[model-chain-unavailable]…」与 evo 形态「自进化分析 run evo-X 失败…: 产物文件未写出…」均把 run id 前置，纯前缀匹配不命中。
3. daemon 日志 ERROR 行本身不含 402/429 字面——指纹面是下游包装文案，修法不是追加 402/429 字符串，而是扩 marker/contains 匹配语义。

## 目标

- provider 链失败/全链冷却签名族加入豁免注册表：code-fix/通用形态按 model-chain-unavailable marker 匹配（常量单源引用 core/agent_runner/provider_circuit.py 的 MODEL_CHAIN_UNAVAILABLE_MARKER，禁止双写字面量）；evo 形态按「产物文件未写出+0 rounds（无 API 往返样本）」双 marker AND 组合匹配收窄。
- 豁免命中路径注明自愈消费者（provider 冷却过期加重派，core/agent_runner/result_gate.py 冷却信封），保留审计计数/日志可见性。
- 防过宽：evo 真契约失败（有 API 往返样本）不得被豁免，仍正常升级。

## 非目标

- 不改 daemon_errors 升级判据本体（阈值/窗口/指纹归一化）；
- 不动既有两条签名族（WIP 重叠/promotion lint）语义；
- 不处理 04:30 断供等其他误报源（另有 analyzed 条目承接）。

## 验收标准

- 同窗两个 provider 链失败 run 的同文案 ERROR 不再升级 critical 告警；
- evo 真契约失败（有 rounds）仍正常升级（防过宽护栏）；
- 既有两条签名族语义不回归；
- tests/test_daemon_errors_selfheal_exemption.py 全绿。