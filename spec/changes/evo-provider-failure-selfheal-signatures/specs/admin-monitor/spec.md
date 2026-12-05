# admin-monitor Specification

## 能力定义

admin_monitor 对 daemon 日志 ERROR 做指纹聚合与升级探测：同错误指纹在窗口内复现达阈值即升级 critical 告警并建议人工检查；对已知的「自愈链路留痕」类错误形态，经 SELF_HEAL_ERROR_SIGNATURES 注册表豁免——命中签名只压制升级（不产 critical、不召唤 Administrator），日志行原样保留，并留可审计命中计数；签名安静 24 小时后告警自动结账。本变更对该能力做两点增量：签名匹配 schema 增加可选 message_contains 子串维度；注册 provider 链失败签名族。

## 设计动机（背景，不构成验收）

provider 链失败的判别特征（0-rounds 文案、provider 标记）位于错误消息中后段，前缀匹配够不着；AND 语义保证宽形态（如任何 run 失败）不被单值误豁免。provider 一次瞬断（欠费 402/限流 429/全候选冷却）的数条重试 ERROR 被升级为「建议重启 daemon」的 critical，对健康 daemon 是有害指令——provider 冷却过期与候选环回退重派已实测自愈闭环（bigmodel 300s 冷却过期后重派命中 glm 成功，零人工介入）。

## ADDED Requirements

### Requirement: provider 链失败留痕不升级 daemon_errors critical

component 等值且错误原文同时含「0 rounds（无 API 往返样本）」与至少一个 provider 标记子串（message_contains 列表全命中 AND 语义）的 ERROR 序列 SHALL 在 daemon_errors 升级判定中被豁免：不产 critical、不建议重启 daemon、不召唤 Administrator；日志行原样保留，命中留可审计计数。裸数字 provider 代码（402/429）MUST NOT 单独作锚，MUST 带上下文 token（如「API Error 402」「Insufficient Balance」）。

#### Scenario: code-fix 组件 0-rounds+provider 标记不升级

- **WHEN** code-fix 组件 ERROR 形如「run 失败…claude CLI failed: Exit code: 1 | latency: run …: 0 rounds（无 API 往返样本）…stderr_tail: …unrecognized_model…」并在窗口内复现达阈值
- **THEN** 不产生 daemon_errors critical，ERROR 首条仍在日志可检索，豁免命中计数 +1（含签名名）

#### Scenario: rounds>0 的真实 run 失败仍升级

- **WHEN** 组件 run 失败 ERROR 含「N rounds（N>0）」延迟摘要（跑过数百轮后死于产品缺陷）、不含 0-rounds 文案
- **THEN** 不命中豁免签名，同指纹窗口复现达阈值仍正常升级 critical

#### Scenario: message_contains 部分命中不豁免

- **WHEN** ERROR 含 0-rounds 文案但 stderr 无任何 provider 标记子串（或反之），仅命中列表部分子串
- **THEN** 视为未命中签名，仍按既有判据升级

### Requirement: 签名匹配 schema 子串维度（message_contains 与 message_prefix 均可选）

SELF_HEAL_ERROR_SIGNATURES 条目 SHALL 支持可选 message_contains 子串列表（与 component 等值 AND、列表内全部命中才豁免）；message_prefix 同转可选，条目缺该键时 SHALL 跳过前缀检查且不抛异常（缺键 KeyError 会打崩 _detect_daemon_errors 逐行匹配循环）；无新增键的既有条目行为 SHALL 保持不变。

#### Scenario: 既有前缀签名回归不变

- **WHEN** wip-overlap-precheck-escalate / promotion-lint-failed 条目（component 等值+前缀匹配）对应 ERROR 复现
- **THEN** 豁免行为与命中计数与 schema 扩展前完全一致

#### Scenario: 无前缀键新条目匹配不崩

- **WHEN** 新注册条目仅含 component+message_contains（无 message_prefix 键），daemon 日志出现任意 ERROR 行
- **THEN** 匹配过程不抛异常（缺键按跳过处理），daemon_errors 检测循环不受影响
