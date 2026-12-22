# Design: provider-failure-selfheal-signatures

## 背景锚点

- 注册表：core/admin_monitor.py:233 条目 schema 注释、:242-256 既有两条签名、:264-276 _match_selfheal_signature（component 等值+startswith）；命中审计计数与 INFO 留痕（既有 1.1 交付）。
- 检测判据：:188-190 DAEMON_ERROR_THRESHOLD=2/WINDOW_MINUTES=10/RECURRENCE_MAX_GAP_MINUTES=5；_detect_daemon_errors :6417 起；critical 文案模板 :6937/:6979。
- 稳定文案锚点：core/agent_runner/latency.py:275 f"run {run_id}: 0 rounds（无 API 往返样本）"——字符串字面量由框架自身生成，形态稳定（时间戳/UUID 已被指纹归一化处理，子串匹配不受影响）。
- 三例指纹形态：fenix-harness.log:34625/34636/34648/34660（本窗 4 条 0-rounds ERROR，**该行号锚点为 11-29 当时快照，fenix-harness.log 已滚动、评审时现行日志仅 6824 行**）；持久证据以 admin_alerts.json 为准：4139fed2e9fe（2bfb500f）、3117413dbd5e（5035139b）、d709cb0f9df5（686b77d6）——评审实测三指纹均在 store 在案，且 code-fix 记录 evidence 实含「0 rounds（无 API 往返样本）」与 stderr_tail `[claude-code:unrecognized_model]` 同条共存、组件标签 `[code-fix]`/`[Fenix Harness]` 与本方案注册组件取值一致。
- 自愈消费者实测：fenix-harness.log:34619 bigmodel 300s 冷却→:34667-34670 4 run 归档→21:08:35 重派命中 glm 成功（21:42:57，319 rounds），零人工介入（同上，日志行号已随滚动失效，闭环叙事以本行概述留存）。
- 母 spec：spec/changes/evo-daemon-errors-selfheal-exemption（已交付未归档，代码 merge commit 81378b323）。

## 方案

1. schema 扩展：SELF_HEAL_ERROR_SIGNATURES 条目增加可选 message_contains 键（子串列表，全命中 AND）；**message_prefix 同转可选**——现实现 `msg.startswith(sig["message_prefix"])` 直取键（core/admin_monitor.py:274），条目缺该键即 KeyError 并打崩 _detect_daemon_errors 逐行匹配，而 provider 族新条目判别特征位于消息中后段、无前缀可锚，MUST 改为 sig.get 缺省语义（缺键跳过前缀检查）；_match_selfheal_signature 匹配序：component 等值 → message_prefix（有键才查）→ message_contains 逐项 in（有键才查）；两可选键均缺省的既有两条签名回归零变化。匹配输入为指纹归一化前的原始 message（_normalize_error_message 仅用于指纹计算，不影响本匹配）。
2. 签名注册：新增 provider 链失败族条目，按组件拆（code-fix、Fenix Harness，后续车道按同 schema 追加）；message_contains=["0 rounds（无 API 往返样本）", "<provider 标记子串>"]，provider 标记取 Insufficient Balance/402/429/unrecognized_model/model-chain-unavailable（按组件实测形态选择，条目 consumer 注明 provider 冷却过期与候选环回退重派自愈）；**裸数字 402/429 禁止单独作锚**——匹配在归一化前原文上进行，run-id 内嵌 epoch 时间戳（实证形态 `run code-fix-1795986223`）可撞出相同数字段造成假豁免，数字标记必须带上下文 token（如「API Error 402」「Insufficient Balance」）。
3. 误豁免防线：AND 语义保证「0 rounds」与 provider 标记缺一不豁免——真实产品缺陷失败（rounds>0）与 daemon 自身故障形态均不含完整组合；若自愈消费者失效（候选环持续全败），持续超窗的新形态 ERROR（换签名）不受豁免仍会升级（母 spec 灰区对冲沿用）。
4. 不接人工复位通道、不改写日志 ERROR 行（母 spec 既有边界保持）。

## 风险

- provider 标记措辞变化（网关改报文）：签名不命中则回退现状（升级误报），不引入新故障；兜底靠指纹归一化已把数字形态（402/429）与文本同权。
- 组件枚举遗漏（新车道组件未注册）：发现一例补一条（数据级变更），机制面零改动。
- unrecognized_model 双起源：provider 侧模型下线之外，daemon 侧模型配置误配亦产生同形态 0-rounds 秒败（admin 通道 unrecognized_model 秒败=瘫痪判别的既有处置经验）——命中豁免的正当性依赖候选环回退重派可自愈成立；若单候选配置误配致持续全败，靠既有灰区对冲（get_selfheal_exempt_hit_counts 命中审计 + 消费端预算超限降级人工告警）兜底可见度，机制面无新增盲区。