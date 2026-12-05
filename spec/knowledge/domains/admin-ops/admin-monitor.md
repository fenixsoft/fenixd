<!-- knowledge: capability=admin-monitor rev=3 sources=spec/archive/2026-09-22-evo-orphaned-state-probe-calibration,spec/archive/2026-12-05-evo-daemon-errors-selfheal-exemption,spec/changes/evo-provider-failure-selfheal-signatures -->

# 异常状态探测口径（admin monitor 探针）

admin monitor 的无驱动探测口径：orphaned_state 孤儿态探测的可见性，与 daemon_errors 复现升级判据的自愈签名豁免面。

## 规则

- run_id 前缀归一按真源全量前缀（`core/agent_runner/run_files.py` 的 `RUN_ID_AGENT_PREFIXES`）还原 spec 名：spec-review/repair/planner/admin 等全部 run 前缀都能还原；`_has_recent_spec_run` 据此识别活跃 run。
- 失败计数前缀子集与归一前缀分离：`_RUN_PREFIXES` 只作计入失败统计的前缀子集（含 `repair-`，不含 `planner-`/`test-`），前缀归一改造不连带改变 `repeated_failures` 计数口径。
- 进程存活探测 `_pgrep_live_worktree` 的匹配集覆盖 `repair-<spec>-`（含 event_bus 孪生）；orphaned_state 三条件判定结构不变（无活动 run / 无存活子进程 / 无待派发）——任一前缀（含 repair-）的 run 文件 mtime 在宽限内即非孤儿。
- admin 处置 run（run_administrator）非零退出时，失败证据包含原始 stderr 摘录、退出码、provider/model 与末 3 条带 timestamp 的事件时间线；原始 stderr 只进证据字段，不回填 error 归因文本（error-attribution-denoise 的降噪语义保持）。
- 告警生命周期语义：signal / disposition pending / disposition failed / escalated 属同一信号的不同阶段，阶段差异由 description 与 status 区分；窗口查重（`AdminStore.latest_signal` → `_throttled`）冷却过期后同信号重新成条属既有语义，不视为重复告警缺陷。
- daemon_errors 升级判据由单源自愈签名注册表（`SELF_HEAL_ERROR_SIGNATURES`，模块级常量不入 config；条目 = name / component / consumer 与可选匹配键 message_prefix、message_contains）豁免已知自愈链路的重复 ERROR 留痕：命中签名跳过 critical 升级与「建议重启 daemon」文案，与既有压制面（窗口阈值/最近间隔判据、重启冷却窗、孪生指纹合并）同层共存且互不影响。
- 签名匹配序固定：component 等值 → message_prefix 前缀命中（有键才查）→ message_contains 子串逐项 in（列表内全部命中才豁免，AND 语义防单值误豁免）。两个匹配键均为可选：条目缺某键即跳过该维度检查且不抛异常（缺键直取会打崩 `_detect_daemon_errors` 逐行匹配循环）；无新增键的既有条目行为不变。匹配输入为指纹归一化前的原始 message（归一化仅服务指纹计算）。
- 前缀锚定签名两条：`wip-overlap-precheck-escalate`（component=worktree_manager，消费者=WIP 等待周期消费者 / merge-only 重试 Timer 自动合回，预算 90 分钟窗口 / 6 轮超限降级人工）；`promotion-lint-failed`（component=pm_engine，消费者=promotion 恢复节拍自动重试 lint，长期停摆由每日龄期盘点兜底可见）。
- provider 链失败签名族按出错组件拆条（code-fix、fenixd，后续车道组件按同 schema 追加即数据级变更）× 每 provider 标记一条（Insufficient Balance / API Error 402 / API Error 429 / unrecognized_model / model-chain-unavailable），每条仅以 component+message_contains 匹配、双子串 AND 锚定：latency 摘要自身生成的稳定无样本文案「0 rounds（无 API 往返样本）」+ 对应 provider 标记——provider 判别特征位于错误消息中后段，无稳定前缀可锚。
- 裸数字 provider 代码（402/429）禁止单独作签名锚：匹配发生在指纹归一化前的原文上，run-id 内嵌 epoch 时间戳可撞出相同数字段造成假豁免；数字标记必须带上下文 token（如「API Error 402」「Insufficient Balance」）。
- provider 族豁免的自愈消费者 = provider 冷却窗过期（如 bigmodel 300s 冷却）后候选环回退重派自动命中下一候选；豁免正当性依赖该回退自愈成立。unrecognized_model 存在 provider 侧模型下线与 daemon 侧模型配置误配双起源，同形态 0-rounds 秒败一并豁免；单候选误配等持续全败形态的可见度由命中审计计数与消费端预算超限降级人工告警兜底（灰区对冲沿用）。
- 误豁免防线：「0 rounds」文案与 provider 标记缺一不豁免，message_contains 部分命中视为未命中仍按既有判据升级——rounds>0 的真实产品缺陷失败与 daemon 自身故障形态均不含完整组合；provider 网关改报文致签名不命中时回退现状（升级误报），不引入新故障面。
- 豁免只压制升级告警：ERROR 日志行保留可检索，daemon_errors 既有判定行为（窗口阈值/最近间隔判据、重启冷却窗、孪生指纹合并）照常运转；窗口内复现与跨日同刻复发两个升级维度对豁免签名一律跳过。
- 跨日复发维度的可见度兜底 = 消费端预算超限降级人工告警 + 命中审计计数；自愈消费者停摆演成真故障时，超限后的新形态 ERROR（换签名/持续超窗）不受豁免影响仍会升级。
- 豁免命中留可审计计数（`get_selfheal_exempt_hit_counts`），审计面区分「已豁免的自愈链路留痕」与「未豁免的真实错误」。
- merge-back precheck 重复拦截源头聚合：同一合回重试窗口内首条拦截保留 ERROR 作首阻取证（首阻记账 `_merge_retry_first_at` 承载，重试侧据其在场判别非首阻），后续重试落聚合 INFO 留痕（含 retry 序号与距首阻间隔），不重复进 daemon_errors 复现计数；「Merge-back blocked」文案全仓唯一消费者即该日志行本身，降级无下游解析破坏面。

## 代码锚点

- 主实现：`core/admin_monitor.py`（`_detect_daemon_errors` 升级判定、`SELF_HEAL_ERROR_SIGNATURES` 注册表与签名匹配、命中审计计数）
- 稳定文案源头：`core/agent_runner/latency.py`（`format_latency_summary` 无样本「0 rounds（无 API 往返样本）」字面量）
- 注册表先例参照：`core/alert_lifecycle.py`（`SELF_HEAL_SIGNAL_TYPES`）
- 源头聚合：`core/worktree_manager/mergeback.py`（escalate 拦截出口日志分级）
- 自愈消费者：`core/pm_engine/dispatch/queue.py`（WIP 等待周期复查与 merge-only 重试）
- 守卫测试：`tests/test_daemon_errors_selfheal_exemption.py`

## 溯源

- 2026-09-22 evo-orphaned-state-probe-calibration（spec/archive/2026-09-22-evo-orphaned-state-probe-calibration） — 修复活跃 repair run 双探测失明的误报：前缀归一全量化、存活探测覆盖 repair、admin 失败 run 证据补全与信号生命周期语义文档化
- 2026-11-16 evo-daemon-errors-selfheal-exemption（spec/archive/2026-12-05-evo-daemon-errors-selfheal-exemption/） — 新增 daemon_errors 升级面的自愈签名豁免注册表（压制升级不删日志+审计计数）与 merge-back 重复拦截源头聚合落行
- 2026-12-05 evo-provider-failure-selfheal-signatures（spec/changes/evo-provider-failure-selfheal-signatures/） — 签名匹配 schema 增加可选 message_contains 子串维度（message_prefix 同转可选、缺键跳过不抛异常），注册 provider 链失败签名族（双子串 AND 锚定与裸数字单锚禁令）
