<!-- knowledge: capability=admin-monitor rev=5 sources=spec/archive/2026-09-22-evo-orphaned-state-probe-calibration,spec/archive/2026-12-05-evo-daemon-errors-selfheal-exemption,spec/changes/evo-provider-failure-selfheal-signatures,spec/changes/evo-add-daemon-errors-provider-chain-exemption,spec/changes/evo-add-adjudication-choice-coverage-and-stale-nudge -->

# 异常状态探测口径（admin monitor 探针）

admin monitor 的无驱动探测与催办口径：orphaned_state 孤儿态探测的可见性、daemon_errors 复现升级判据的自愈签名豁免面，以及未处理升级/信号类告警的 24h 超龄附载催办与 72h severity 升档。

## 规则

- run_id 前缀归一按真源全量前缀（`core/agent_runner/run_files.py` 的 `RUN_ID_AGENT_PREFIXES`）还原 spec 名：spec-review/repair/planner/admin 等全部 run 前缀都能还原；`_has_recent_spec_run` 据此识别活跃 run。
- 失败计数前缀子集与归一前缀分离：`_RUN_PREFIXES` 只作计入失败统计的前缀子集（含 `repair-`，不含 `planner-`/`test-`），前缀归一改造不连带改变 `repeated_failures` 计数口径。
- 进程存活探测 `_pgrep_live_worktree` 的匹配集覆盖 `repair-<spec>-`（含 event_bus 孪生）；orphaned_state 三条件判定结构不变（无活动 run / 无存活子进程 / 无待派发）——任一前缀（含 repair-）的 run 文件 mtime 在宽限内即非孤儿。
- admin 处置 run（run_administrator）非零退出时，失败证据包含原始 stderr 摘录、退出码、provider/model 与末 3 条带 timestamp 的事件时间线；原始 stderr 只进证据字段，不回填 error 归因文本（error-attribution-denoise 的降噪语义保持）。
- 告警生命周期语义：signal / disposition pending / disposition failed / escalated 属同一信号的不同阶段，阶段差异由 description 与 status 区分；窗口查重（`AdminStore.latest_signal` → `_throttled`）冷却过期后同信号重新成条属既有语义，不视为重复告警缺陷。
- daemon_errors 升级判据由单源自愈签名注册表（`SELF_HEAL_ERROR_SIGNATURES`，模块级常量不入 config；条目 = name / component / consumer 与可选匹配键 message_prefix、message_contains）豁免已知自愈链路的重复 ERROR 留痕：命中签名跳过 critical 升级与「建议重启 daemon」文案，与既有压制面（窗口阈值/最近间隔判据、重启冷却窗、孪生指纹合并）同层共存且互不影响。
- 签名匹配序固定：component 等值 → message_prefix 前缀命中（有键才查）→ message_contains 子串逐项 in（列表内全部命中才豁免，AND 语义防单值误豁免）。两个匹配键均为可选：条目缺某键即跳过该维度检查且不抛异常（缺键直取会打崩 `_detect_daemon_errors` 逐行匹配循环）；无新增键的既有条目行为不变。匹配输入为指纹归一化前的原始 message（归一化仅服务指纹计算）。
- 前缀锚定签名两条：`wip-overlap-precheck-escalate`（component=worktree_manager，消费者=WIP 等待周期消费者 / merge-only 重试 Timer 自动合回，预算 90 分钟窗口 / 6 轮超限降级人工）；`promotion-lint-failed`（component=pm_engine，消费者=promotion 恢复节拍自动重试 lint，长期停摆由每日龄期盘点兜底可见）。
- provider 链失败签名族按出错组件拆条（code-fix、Fenix Harness，后续车道组件按同 schema 追加即数据级变更）× 每 provider 标记一条（Insufficient Balance / API Error 402 / API Error 429 / unrecognized_model / model-chain-unavailable），每条仅以 component+message_contains 匹配、双子串 AND 锚定：latency 摘要自身生成的稳定无样本文案「0 rounds（无 API 往返样本）」+ 对应 provider 标记——provider 判别特征位于错误消息中后段，无稳定前缀可锚。
- 裸数字 provider 代码（402/429）禁止单独作签名锚：匹配发生在指纹归一化前的原文上，run-id 内嵌 epoch 时间戳可撞出相同数字段造成假豁免；数字标记必须带上下文 token（如「API Error 402」「Insufficient Balance」）。
- provider 族豁免的自愈消费者 = provider 冷却窗过期（如 bigmodel 300s 冷却）后候选环回退重派自动命中下一候选；豁免正当性依赖该回退自愈成立。unrecognized_model 存在 provider 侧模型下线与 daemon 侧模型配置误配双起源，同形态 0-rounds 秒败一并豁免；单候选误配等持续全败形态的可见度由命中审计计数与消费端预算超限降级人工告警兜底（灰区对冲沿用）。
- 误豁免防线：「0 rounds」文案与 provider 标记缺一不豁免，message_contains 部分命中视为未命中仍按既有判据升级——rounds>0 的真实产品缺陷失败与 daemon 自身故障形态均不含完整组合；provider 网关改报文致签名不命中时回退现状（升级误报），不引入新故障面。
- provider 族的两条补全形态（evo-add-daemon-errors-provider-chain-exemption，注册表现行全集 = wip/promotion 两条 + provider 族 10 条 + 补全两条，共 14 条）：
  - `codefix-chain-unavailable-marker-only`（component=code-fix，仅 message_contains 单锚）：`MODEL_CHAIN_UNAVAILABLE_MARKER`（常量单源 import 自 `core/agent_runner/provider_circuit.py:166`，模块加载失败兜底跳过条目登记、fail-closed 回到现状升级，禁双写字面量）——11-27 实测形态 ERROR 行只含 marker、无「0 rounds」文案，provider 族「0 rounds+provider 标记」双 marker AND 吃不下；该 marker 仅由候选环耗尽/链分配失效路径注入，单锚形态实证为链耗尽自愈留痕。
  - `evo-product-missing-zero-rounds`（component=Fenix Harness，双子串 AND）：「产物文件未写出」（core/evolution.py:3258 ContractError）+ 完整稳定文案「0 rounds（无 API 往返样本）」（core/agent_runner/latency.py:373）——11-28 实测形态 402 在外层归因、ERROR 行无任何 provider 标记；裸「0 rounds」禁作锚（`10 rounds`/`20 rounds`/`100 rounds` 均含该子串，会误豁免真失败），MUST 用完整文案。
  - 补全条目的自愈消费者：code-fix 条目 = provider 切换冷却 300s（`PROVIDER_SWITCH_COOLDOWN_SECONDS`，core/agent_runner/provider_circuit.py:45）过期后候选环回退重派命中下一候选，code-fix 编排链重投递由 `core/code_fix.py` `_resubmit` 承接；evo 条目 = 水位不推进 → 下一自进化检查点自动重试（fenixd.py `_evolution_worker`）。429/停滞冷却信封（core/agent_runner/result_gate.py 的 ratelimit/stall redispatch）不是本族消费者——那是 429/API 停滞意图路径，与「链耗尽/0-rounds」形态不对应。
- 豁免只压制升级告警：ERROR 日志行保留可检索，daemon_errors 既有判定行为（窗口阈值/最近间隔判据、重启冷却窗、孪生指纹合并）照常运转；窗口内复现与跨日同刻复发两个升级维度对豁免签名一律跳过。
- 跨日复发维度的可见度兜底 = 消费端预算超限降级人工告警 + 命中审计计数；自愈消费者停摆演成真故障时，超限后的新形态 ERROR（换签名/持续超窗）不受豁免影响仍会升级。
- 豁免命中留可审计计数（`get_selfheal_exempt_hit_counts`），审计面区分「已豁免的自愈链路留痕」与「未豁免的真实错误」。
- merge-back precheck 重复拦截源头聚合：同一合回重试窗口内首条拦截保留 ERROR 作首阻取证（首阻记账 `_merge_retry_first_at` 承载，重试侧据其在场判别非首阻），后续重试落聚合 INFO 留痕（含 retry 序号与距首阻间隔），不重复进 daemon_errors 复现计数；「Merge-back blocked」文案全仓唯一消费者即该日志行本身，降级无下游解析破坏面。
- 超龄告警催办·24h 附载：Administrator 唤起单点 `_invoke_administrator`（自动检测与手动 invoke 全覆盖；escalation_chain 链派发直调 `run_administrator`，不在附载范围）派发前扫描 `AdminStore.read_all()`，对未 handled、kind∈(ESCALATION, SIGNAL)、`created` 龄期≥24h 的告警把摘要与 `choices_for` 选项附载进 signal 的拷贝（evidence/description）：按龄期降序至多 5 条（`STALE_NUDGE_MAX_ITEMS`），单条摘要截断（`STALE_NUDGE_ITEM_TRUNC`）防 prompt 撑爆；未注册信号只附摘要（choices 为空）；created 缺失/不可解析跳过；MUST NOT 就地改写调用方 dict、MUST NOT 覆盖既有 chain_choices 键；附载自身失败 fail-open 不阻断唤起。
- 超龄告警催办·72h 升档：`run_once` 周期巡检段 `_bump_stale_severity` 对龄期≥72h（`STALE_SEVERITY_BUMP_HOURS`）、未 handled 且 severity=major 的告警经 `AdminStore.update_records` 升为 critical 并写 `stale_severity_bumped_at` 标记，恰一次（已带标记不再改动）；仅 major 生效——critical 不变，warning/minor/info 不动（避免低档位被意外推入 HUMAN_SEVERITIES 人工队列造成告警洪泛）；升档在周期巡检执行，不在告警写入时。
- 龄期口径单源：附载阈值与盘点助手单源在 `core/self_review.py`（`UNHANDLED_ESCALATION_AGING_HOURS=24` / `_unhandled_escalation_aging`，kind 参数化），monitor 只引用不复制；该助手对 ESCALATION 的既有过滤面与每日自省摘要渲染口径不变（SIGNAL 类龄期由 monitor 侧按 kind 集自扫，不为迁就催办改变自省过滤面）。

## 代码锚点

- 主实现：`core/admin_monitor.py`（`_detect_daemon_errors` 升级判定、`SELF_HEAL_ERROR_SIGNATURES` 注册表与签名匹配、命中审计计数）
- 超龄催办：`core/admin_monitor.py`（`_attach_stale_alert_nudge`、`_bump_stale_severity` 与 `STALE_NUDGE_MAX_ITEMS`/`STALE_NUDGE_ITEM_TRUNC`/`STALE_SEVERITY_BUMP_HOURS` 常量）；龄期口径单源：`core/self_review.py`（`UNHANDLED_ESCALATION_AGING_HOURS`/`_unhandled_escalation_aging`）
- 稳定文案源头：`core/agent_runner/latency.py`（`format_latency_summary` 无样本「0 rounds（无 API 往返样本）」字面量）
- marker 单源：`core/agent_runner/provider_circuit.py`（`MODEL_CHAIN_UNAVAILABLE_MARKER` 常量与 `PROVIDER_SWITCH_COOLDOWN_SECONDS` 冷却窗）；「产物文件未写出」出点：`core/evolution.py`（ContractError）
- 注册表先例参照：`core/alert_lifecycle.py`（`SELF_HEAL_SIGNAL_TYPES`）
- 源头聚合：`core/worktree_manager/mergeback.py`（escalate 拦截出口日志分级）
- 自愈消费者：`core/pm_engine/dispatch/queue.py`（WIP 等待周期复查与 merge-only 重试）
- 守卫测试：`tests/test_daemon_errors_selfheal_exemption.py`、`tests/test_adjudication_choice_coverage_stale_nudge.py`（附载拷贝语义/条数上限/升档恰一次/自省口径不回归）

## 溯源

- 2026-09-22 evo-orphaned-state-probe-calibration（spec/archive/2026-09-22-evo-orphaned-state-probe-calibration） — 修复活跃 repair run 双探测失明的误报：前缀归一全量化、存活探测覆盖 repair、admin 失败 run 证据补全与信号生命周期语义文档化
- 2026-11-16 evo-daemon-errors-selfheal-exemption（spec/archive/2026-12-05-evo-daemon-errors-selfheal-exemption/） — 新增 daemon_errors 升级面的自愈签名豁免注册表（压制升级不删日志+审计计数）与 merge-back 重复拦截源头聚合落行
- 2026-12-05 evo-provider-failure-selfheal-signatures（spec/changes/evo-provider-failure-selfheal-signatures/） — 签名匹配 schema 增加可选 message_contains 子串维度（message_prefix 同转可选、缺键跳过不抛异常），注册 provider 链失败签名族（双子串 AND 锚定与裸数字单锚禁令）
- 2026-12-05 evo-add-daemon-errors-provider-chain-exemption（spec/changes/evo-add-daemon-errors-provider-chain-exemption/） — 注册表补全 provider 链失败豁免签名族两条补全形态：code-fix marker 单锚（marker 单源 import、加载失败跳过登记）与 evo 产物缺失 0-rounds 双锚（完整稳定文案锚、裸「0 rounds」禁令），各自愈消费者入条目
- 2026-12-05 evo-add-adjudication-choice-coverage-and-stale-nudge（spec/changes/evo-add-adjudication-choice-coverage-and-stale-nudge/） — 新增超龄告警催办双机制：24h 附载挂 `_invoke_administrator` 单点（5 条上限/单条截断/拷贝不就地改写/链派发不在范围）与 72h major→critical 恰一次升档（marker 防重复、低档位不动）；龄期口径单源引用 self_review（自省摘要渲染不变）
