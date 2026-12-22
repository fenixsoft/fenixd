# Proposal: provider-failure-selfheal-signatures（provider 失败族自愈豁免签名）

## 背景

daemon_errors 升级面（同错误指纹 10 分钟窗口频次判据）纯形态级，不区分 daemon 自身故障与 provider 链失败的下游留痕：provider 一次瞬断（欠费 402/限流 429/全候选冷却）的数条重试 ERROR 被升级为「建议重启 daemon」的 critical——对健康 daemon 是有害指令（历史四次重启杀在飞 run 成灾），且告警召唤的处置 run 自身会被同一 provider 错误秒杀（升级链自我吞噬，2026-11-29 实证）。

同族误报已连续三窗各一例：11-27 指纹 2bfb500f（DNS 探测失败/全候选冷却，恰逢每日网络断供窗口）、11-28 指纹 5035139b（Fenix Harness 组件 evo run 0-rounds 死，402 实证）、11-29 指纹 686b77d6（code-fix 组件 0-rounds 死，402）。三例全部靠 24 小时静默自然过期，无一被人处置。

豁免注册表（evo-daemon-errors-selfheal-exemption 交付，已投运）仅含 wip-overlap-precheck-escalate 与 promotion-lint-failed 两条签名，provider 族零覆盖。

## 目标

1. 豁免签名匹配 schema 增加可选 message_contains 子串维度，使签名可锚定位于错误消息中后段的判别特征（既有前缀条目行为不变；message_prefix 同转可选——新条目可仅以 component+message_contains 匹配，缺前缀键跳过前缀检查）。
2. 注册 provider 链失败签名族：按实际出错的组件拆条，message_contains 以 AND 语义锚定稳定文案「0 rounds（无 API 往返样本）」（core/agent_runner/latency.py:275 字面量）+provider 标记（Insufficient Balance/402/429/unrecognized_model/model-chain-unavailable；裸数字 402/429 锚定时 MUST 带上下文 token 如「API Error 402」——匹配发生在指纹归一化前的原文上，run-id 内嵌 epoch 时间戳可撞出相同数字段造成假豁免），consumer 注明 provider 冷却过期与候选环回退重派自愈。

## 非目标

- 不用宽前缀匹配整车道「run 失败」类 ERROR（会把含真实产品缺陷的几百轮失败一并豁免，误豁免面过大）
- 不改 daemon_errors 检测判据本体（阈值/窗口/冷却窗/孪生合并）
- 不影响豁免命中审计计数与超限降级兜底（既有灰区对冲保持）

## 交付

1. core/admin_monitor.py：_match_selfheal_signature 支持可选 message_contains；注册 provider 失败族签名条目。
2. tests/test_daemon_errors_selfheal_exemption.py：覆盖 402/unrecognized_model 形态不升级、真实 run 失败（rounds>0）仍升级的负例、既有两条签名回归。