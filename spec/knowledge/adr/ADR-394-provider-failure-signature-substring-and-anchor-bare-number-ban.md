# ADR-394：provider 失败签名族以中后段子串 AND 锚定，裸数字禁止单锚

date: 2026-12-05
status: accepted

## Context

provider 一次瞬断（欠费 402 / 限流 429 / 模型下线 / 全候选冷却）会在 runner 层留下数条 0-rounds ERROR；daemon_errors 升级判据是纯形态级，无法区分这类下游留痕与 daemon 自身故障——瞬断重试 ERROR 被升级为「建议重启 daemon」的 critical，对健康 daemon 是有害指令（历史多次重启杀在飞 run），且告警召唤的处置 run 自身会被同一 provider 错误秒杀（升级链自我吞噬）。自愈签名注册表（ADR-371）既有条目全部以 message_prefix 前缀锚定，而 provider 失败的判别特征（0-rounds 无样本文案、provider 标记）位于错误消息中后段，前缀够不着；用宽前缀匹配整车道「run 失败」类 ERROR 又会把含真实产品缺陷的失败一并豁免，误豁免面过大。

## Decision

签名匹配 schema 双维度可选化：注册表条目在 component 等值（恒必要）之外，message_prefix 与 message_contains（子串列表，列表内全部命中 AND）均为可选匹配键，条目缺某键即跳过该维度检查且不抛异常（缺键直取会打崩 `_detect_daemon_errors` 逐行匹配循环）；匹配输入为指纹归一化前的原始 message。provider 链失败按出错组件拆条注册（code-fix、Fenix Harness，后续车道组件按同 schema 追加，数据级变更零机制改动），每条仅以 component+message_contains 双子串 AND 锚定：latency 摘要自身生成的稳定无样本文案（「0 rounds（无 API 往返样本）」，框架字面量、时间戳/UUID 已被指纹归一化处理不影响子串匹配）+ provider 标记子串。裸数字 provider 代码（402/429）MUST NOT 单独作锚——匹配在归一化前原文上进行，run-id 内嵌 epoch 时间戳（实证形态 `run code-fix-1795986223`）可撞出相同数字段造成假豁免，数字标记必须带上下文 token（如「API Error 402」「Insufficient Balance」）。豁免正当性锚定在「候选环回退重派自愈成立」之上；不接人工复位通道、不改写日志 ERROR 行（ADR-371 边界沿用）。

## Consequences

「0 rounds」文案与 provider 标记缺一不豁免：rounds>0 的真实产品缺陷失败与 daemon 自身故障形态均不含完整组合，message_contains 部分命中视为未命中照常升级。provider 网关改报文致签名不命中时回退现状（升级误报），不引入新故障面。unrecognized_model 存在 provider 侧模型下线与 daemon 侧模型配置误配双起源，同形态 0-rounds 秒败一并豁免；单候选误配致候选环持续全败时豁免失去自愈正当性，可见度由命中审计计数与消费端预算超限降级人工告警兜底（ADR-371 灰区对冲沿用），机制面无新增盲区。组件枚举遗漏的处置是发现一例补一条（数据级），机制面零改动。
