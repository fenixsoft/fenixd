# 提案：daemon_errors 升级面补全 provider 链失败豁免签名族

## 背景

daemon_errors 升级面（core/admin_monitor.py：同错误指纹 10 分钟窗口复现 2 次即升级 critical）在 2026-11-27、11-28 连续两窗把「provider 链失败」误判为 daemon 故障：

- 上窗告警 4139fed2e9fe（指纹 2bfb500f，11-27，component=code-fix）；
- 本窗告警 3117413dbd5e（指纹 5035139b，2026-11-28T18:28:54Z，component=Fenix Harness，critical），文案「建议检查根因并重启 daemon」——彼时按建议重启会经启动清扫硬杀在飞复核 run（evo-1795890821）。真实死因是自进化 run 0 rounds 秒挂（402 实证在外层归因，ERROR 行本身不含 402 字面），daemon 全程健康。

两起原文（fenix-harness.log 实录）：
- 11-27：`code-fix run 失败（run code-fix-1795811476）: [model-chain-unavailable] 车道 code-fix（spec=code-review-fix）链上全部 2 个候选处于冷却/不可用（未启动进程）`
- 11-28：`自进化分析 run evo-1795890520 失败（水位不推进）: 产物文件未写出: [Errno 2] ...（CLI 退出异常: claude CLI failed: Exit code: 1 | latency: run evo-1795890520: 0 rounds（无 API 往返样本））`

## 问题

1. 豁免注册表已由 `evo-provider-failure-selfheal-signatures`（created 2026-12-01，已 merge 9b08c02fe）扩展出 `message_prefix` / `message_contains` 可选匹配键与 provider 链失败族条目（core/admin_monitor.py:236-303），但本 SPEC 的两起实测形态仍不命中：
   - 11-27 code-fix 原文只含 `[model-chain-unavailable]`、无「0 rounds（无 API 往返样本）」；既有 provider 族条目要求「0 rounds」+ provider 标记双 marker AND，故不命中。
   - 11-28 Fenix Harness 原文含「产物文件未写出」+「0 rounds（无 API 往返样本）」、无任何 provider 标记（402 不在 ERROR 行内）；既有条目要求 provider 标记，故不命中。
   - 实测 `_match_selfheal_signature` 对两条原文均返回 `None`。
2. 纯前缀匹配吃不下本族：判别特征位于消息中后段（run id / 产物路径前置），须用既有 `message_contains` 子串锚定；schema 已具备，缺的是条目登记与锚选择。
3. daemon 日志 ERROR 行本身不含 402/429 字面——修法不是追加 402/429 字符串，而是按两起实测形态登记可锚 marker 组合。

## 目标

- **复用**既有 `SELF_HEAL_ERROR_SIGNATURES` 的 `message_prefix` / `message_contains` 可选 schema（不重构、不新增 `marker_all` 等键），补充两条签名：
  1. code-fix 全候选冷却/链不可用：`component="code-fix"` + `message_contains=[MODEL_CHAIN_UNAVAILABLE_MARKER]`；marker 单源引用 `core/agent_runner/provider_circuit.py:166` 的常量，禁止在本 SPEC 新增条目内双写字面量（module-level import 安全：admin_monitor.py:96-100 已有同包模块级 import 先例，实测导入 admin_monitor 已加载 provider_circuit）。
  2. evo 产物缺失 0-rounds 死：`component="fenixd"` + `message_contains=["产物文件未写出", "0 rounds（无 API 往返样本）"]`（双 marker AND）；MUST 用完整稳定文案「0 rounds（无 API 往返样本）」，禁用裸 `"0 rounds"`——`10 rounds` / `20 rounds` / `100 rounds` 均含该子串，会误命中真实失败。
- 豁免条目注明自愈消费者：provider 切换冷却（`PROVIDER_SWITCH_COOLDOWN_SECONDS=300`，core/agent_runner/provider_circuit.py:45）过期后候选环回退重派；evo 水位不推进 → 下一自进化检查点自动重试（fenixd.py:6695-6701）。保留审计计数/日志可见性。
- 防过宽：evo 真契约失败（有 API 往返样本，无「0 rounds」文案）不得被豁免，仍正常升级。

## 非目标

- 不改 daemon_errors 升级判据本体（阈值/窗口/指纹归一化）；
- 不动既有两条签名族（WIP 重叠/promotion lint）与已落地的 provider 族 10 条条目语义；
- 不重构既有 `message_prefix` / `message_contains` schema 与匹配函数分派（该扩展已由 evo-provider-failure-selfheal-signatures 交付）；
- 不处理 04:30 断供等其他误报源（另有 analyzed 条目承接）。

## 验收标准

- 两起实测原文形态（11-27 code-fix marker-only；11-28 Fenix Harness 产物缺失+0 rounds）的同指纹重复 ERROR 不再升级 critical 告警；
- evo 真契约失败（有 rounds）仍正常升级（防过宽护栏）；
- 既有两条签名族与 provider 族既有 10 条条目语义不回归；
- tests/test_daemon_errors_selfheal_exemption.py 全绿。
