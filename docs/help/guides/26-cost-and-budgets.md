# 成本与预算

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本页给出 fast-track 与 full 各自的 token 量级参考，说明预算告警的设置方式与相关配置键，并介绍用项目自己的实测数据估算预算、在费用失控时止损的方法。

## 花费量级

你可以在 Dashboard 的几处直接看到花费：概览页「Token 消耗」卡展示最近 20 个有消耗 SPEC 的合计与平均；SPEC 详情页展示该 SPEC 的累计输入/输出 token、本地计价成本，以及时间轴上每个 run 节点的成本标注（配置了模型单价时）；`/fenix-process <spec-name>` 的输出里也有成本段。验证报告的「本链增量 Token」只看验证链的增量（主要是规划出题段），不代表 SPEC 总花费。

预算和告警按**累计 input token**计算（包含缓存读与缓存写分项，输出 token 单列、不计入预算比例）。下表是按本仓自用样本整理的**量级区间**：

| 模式 | 典型 input token 量级 | 典型端到端耗时 | 主要成本来源 |
|------|----------------------|----------------|--------------|
| fast-track | 百万级到千万级（单 Agent 一次调用完成实现与验证，常见数百万到一千万上下；任务面大或 run 内多次修复可达千万级） | 分钟级到半小时级（本仓常见 6–46 分钟） | 一次调用内的全部输入/输出，没有独立规划、独立验证链 |
| full | 常见千万级（验证链规划段的增量本身常在数百万到千万级，叠加实现与修复轮后整体更高） | 小时级（取决于验证场景数、重试与修复轮次） | 多次调用叠加；验证重试、修复轮与派生 fix 是主要放大器 |

> **实测口径、随模型变化**：以上是量级区间，不是报价。仓库归档验证报告的「本链增量 Token」统计中，中位约 3.3M，九成在 14M 以内，长链可到 44M 量级（该口径主要覆盖验证链的规划出题消耗，不含实现 run）；它只能说明「大概在哪个数量级」。实际花费随模型与上下文长度变化，也受验证场景数与修复轮数影响，不同模型的单价也相差数量级，因此本篇不写死金额。想换算成钱，你需要先配好 Provider 计费单价，再看 Dashboard 的本地计价结果。

口径提醒：经默认网关路由的模型，回传 usage 可能全为 0，Dashboard 上累计 token 与成本显示 0 是数据形态，不是采集故障；这类角色也无法触发准确的 token 预算告警。要给某些角色计量并设预算，你可以在 `agents.models` 里为其分配直连 Provider，并在 SPEC 时间轴核对实际驱动的 `model@provider`（见[配置参考 · llm](../reference/09-config.md#llm)）。

## 预算告警设置

三档比例是内置的（80% / 95% / 100%），不能单独改比例；你能设的是预算上限 `agents.token_budget_millions`（单位：百万 input token；设为 0 关闭预算检查）。它是项目级阈值，按每个 SPEC 各自的累计 input token 计算占比。

![设置页的 Budget 页签：token 预算与实现尝试预算等键](../images/08-settings-token.png)

你可以通过下面任一方式设置：

- 在 Dashboard 打开「配置」→「预算」页签，修改「Token 预算」并保存；
- 直接编辑 `.fenix/config.yaml` 的 `agents` 段，保存后约 30 秒热更新生效。

键的默认值、取值范围与生效方式见[配置参考 · agents](../reference/09-config.md#agents)。

| 累计用量占预算 | 告警档 | 你会看到什么 |
|----------------|--------|--------------|
| 80% | warning「预算 80% 提醒告警」 | 告警记录留一条；每个 SPEC 在这一档只发一次 |
| 95% | major「预算 95% 近满告警」 | 进入人工待处理队列，附带三个处置选项：知情确认 / 冻结止损 / 调大预算；单轮消费从 80% 以下一步越过 100% 时，这一档也会在同轮补发，不会因跳变静默 |
| 100% | warning「预算 100% 警告」 | 告警记录留一条；每个 SPEC 在这一档只发一次 |

三档告警都不会自动冻结 SPEC，处置由你决定。收到 95% major 告警后，告警处置里有下面几种选择：

| 处置 | 效果 |
|------|------|
| 知情确认 | 确认消耗符合预期，只关闭这条告警，不改动 SPEC 状态 |
| 冻结止损 | 立即冻结该 SPEC（进入 `blocked` + 冻结标记），停止自动派发并终止在跑 agent，保留现场以便解冻后续做 |
| 调大预算 | 把 `agents.token_budget_millions` 翻倍（写入项目级配置）并复位三档告警标记，之后再烧到新阈值会重新告警 |

如果你希望临近预算时自动收敛而不是只提醒，还可以在 `agents` 段设置 `agents.token_conserve_ratio`（0 到 1 之间的小数，不配置则关闭）：达到该比例后，judge 重跑额度会被压缩，下一轮验证收敛到失败场景及其前置/下游链路，子集外的结果沿用前次全量报告。该键的校验与治理细节见 [token 预算治理](../../../spec/knowledge/domains/cost-observability/token-budget-governance.md)，同段配置约定见[配置参考 · agents](../reference/09-config.md#agents)。

## 相关预算键一览

想限制别的失控面时，以下键可作为补充。它们的默认值、范围与生效方式统一以[配置参考 · agents](../reference/09-config.md#agents)为准，本篇不重复数值：

| 想限制什么 | 配置键 | 你可以预期的效果 |
|------------|--------|------------------|
| 实现尝试次数 | `agents.impl_run_budget` | 达到上限后 SPEC 进入 `blocked` 并给人工告警，不再自动重派 |
| 单 SPEC token 上限 | `agents.token_budget_millions` | 触发上面的三档告警，不自动冻结 |
| 每日总 run 数 | `agents.daily_run_limit` | 当日达到上限后停止派发，UTC 次日归零 |
| 单 run 轮数 | `agents.max_turns` | 单次 Agent 调用超过轮数上限会被终止 |
| 单 run 超时与续期 | `agents.run_timeout_seconds` / `agents.timeout_supervision` | 到达超时后按活性判定续期或终止 |
| 停滞 run 提前止损 | `agents.run_stall_budget_enabled` / `agents.run_stall_budget_stalls` / `agents.run_stall_budget_window_minutes` | 开启后，观测窗内持续停滞的 run 会被提前终止并保全现场 |

## 费用估算

1. **用同类 SPEC 的实测做锚**：先正常跑几个 fast-track / full SPEC，在 Dashboard 概览页「Token 消耗」卡看最近 20 个有消耗 SPEC 的合计与平均；点进 SPEC 详情页看单个 SPEC 的累计 token、本地计价成本与时间轴各 run 的成本；也可以用 `/fenix-process <spec-name>` 看成本段。
2. **配好计价单价再看金额**：在 Dashboard 设置页「模型」页签的 Provider 卡片打开「启用计费」，为该 Provider 下的模型填四项单价（Input / Output / Cache Read / Cache Creation，单位 $/1M tokens）；等价于 `.fenix/config.yaml` 的 `llm.providers[].billing`（`enabled` + `prices[]`，见[配置参考 · llm](../reference/09-config.md#llm)）。金额只按本地配置单价计算；未配单价或计费关闭时显示「成本不可用」，不会伪造 $0.00。
3. **按实测设预算**：三档阈值固定，把 `agents.token_budget_millions` 设在你能接受的单 SPEC 止损线附近，让 95% major 在真正失控前出现。举例示意：同类 full SPEC 实测多在 10–20M、你能接受最多 30M，可以把预算设在 30–40M 量级，95% 档就会落在约 29–38M。不要照抄别人的默认值，模型、场景数或修复轮变了就重新评估。
4. **分清正常重试与失控**：反复失败导致的修复轮，超时续期空转，以及多个同根 fix 并行，是最常见的放大项。优先缩短失败循环，再考虑加预算；具体现象与处置见[FAQ 第 3 条](../runbooks/12-faq.md#3-token-消耗异常)。

## 费用失控止损

先查[FAQ 第 3 条：烧钱快（token 消耗异常）](../runbooks/12-faq.md#3-token-消耗异常)，按「现象 → 根因 → 处置」定位是验证反复失败、续期空转还是并行 fix。常用止损入口：

| 你想做什么 | 入口 | 效果 |
|------------|------|------|
| 立刻停下某个 SPEC | Dashboard 该 SPEC 行的「冻结」（操作说明见 [FAQ 第 9 条](../runbooks/12-faq.md#9-人工接管-spec)与[冻结与解冻](../getting-started/03-lifecycle.md#冻结与解冻)） | 进入 `blocked` + 冻结标记，立即终止在跑 agent 并保全现场；处理完解冻可续做 |
| 从告警直接止损 | 运维记录页 95% major 告警的处置选项「冻结止损」 | 冻结该 SPEC 并停止自动派发；你也可以改选「调大预算」或「知情确认」 |
| 让停滞 run 自动止损 | `agents.run_stall_budget_enabled` 及配套 `agents.run_stall_budget_stalls`、`agents.run_stall_budget_window_minutes`（见[配置参考](../reference/09-config.md#agents)与 [run 止损](07-governance-safeguards.md#run-止损run-stall-budget)） | 观测窗内持续低效停滞的 run 被主动终止并写 WIP checkpoint，不再靠超时续期硬拖 |
| 减少超时续期空转 | `agents.timeout_supervision.max_extensions` 调小或置 0（见[配置参考 · agents.timeout_supervision](../reference/09-config.md#agentstimeout_supervision)） | 到达超时后更早终止，不再多次续期 |
| 限制重复实现与重派 | `agents.impl_run_budget`、`agents.max_retries`（见[配置参考](../reference/09-config.md#agents)） | 达到预算或重试上限后转 `blocked`，交人工处理 |
| 确认修复轮是否在打转 | 看 `.fenix/verify-progress/<spec>/` 的重验轮数、失败截图与报告（见[验证体系](05-verification.md)） | 修复循环有轮数熔断；确认根因或契约问题比继续加预算更有效 |

## 相关文档

- [故障排查](../runbooks/12-faq.md) — 烧钱快、人工接管与常见故障的现象→根因→处置
- [配置参考](../reference/09-config.md) — 预算与计费键，以及超时和 run 止损键
- [治理与保障](07-governance-safeguards.md) — 三类预算、超时活性监督与 run 止损的完整语义
- [Dashboard 操作手册](08-dashboard.md) — 概览 Token 消耗卡与 SPEC 详情，设置页的预算与模型页签，以及运维记录页
- [文件与数据地图](../reference/10-artifacts.md) — 验证产物、告警与运行记录的存放位置
- 实现与口径细节（写给维护者）：[成本观测与金额展示](../../../spec/knowledge/domains/cost-observability/cost-observability.md)、[token 预算治理](../../../spec/knowledge/domains/cost-observability/token-budget-governance.md)
