# Agent 运行时
> 最后更新：2026-12-17 15:50 UTC+8

Agent 运行时：agent 进程托管与信号处理、非交互运行契约、提示词文件化与提示词编写设计规则、agent 产物语言解析（SPEC 级 locale 覆盖优先于项目 locale、按实现对象归属选粒度、提示词末尾注入段运行时声明）、run 产物留存与判死 run 终态产物保全捞回、超时与轮次上限生命周期、提示词层效率治理。run_metrics 计量的网关零用量终局回填、planner-plan 车道输出纪律与审查/修复车道输出纪律也在此域。本域能力页清单如下。

## 能力页

| 能力页 | 简介 | 更新时间 |
| --- | --- | --- |
| [agent-runner](agent-runner.md) | agent 进程托管与信号处理 | 2026-10-03 04:59 |
| [agent-runner-modules](agent-runner-modules.md) | agent runner 模块化结构 | 2026-10-03 04:59 |
| [agent-noninteractive-contract](agent-noninteractive-contract.md) | agent 非交互运行契约（含后台任务等待语义） | 2026-11-04 15:41 |
| [agent-prompt-files](agent-prompt-files.md) | agent 提示词文件化注入与修改纪律（含无项目级特殊处理定调、dist 不入库口径） | 2026-11-04 17:07 |
| [agent-prompt-authoring](agent-prompt-authoring.md) | 提示词编写设计规则（语义约束 vs 数字上限、硬行为机械化兜底、3 次失败止损、门禁型 agent 消费触发者） | 2026-11-04 15:41 |
| [locale-artifact-language](locale-artifact-language.md) | agent 产物语言解析与注入（SPEC `locale` → 项目 locale → `zh` 三级解析链、按实现对象归属选粒度、提示词末尾「产物语言」注入段、全构建路径与 knowledge 三车道覆盖、产物语言与界面语言解耦、提示词禁硬编码产物语言、产出侧写 `locale`（脚手架默认写入）与双语标题、晋升 lint 取值校验与缺失告警、`/api/specs` 透传） | 2026-12-17 15:50 |
| [agent-run-params-config](agent-run-params-config.md) | agent 运行参数配置 | 2026-10-03 04:59 |
| [agent-run-artifacts](agent-run-artifacts.md) | run 产物目录与转录留存 | 2026-10-03 04:59 |
| [run-terminal-artifact-salvage](run-terminal-artifact-salvage.md) | maintenance 直调车道（每日自省/admin 处置）判死 run 终态产物保全与捞回（有效内容判据与零产物硬门同源、`.failed` 同目录留档防覆盖、`salvage_path` 双信封字段、留档不自动采纳显式捞回） | 2026-12-05 10:18 |
| [run-metrics-usage-backfill](run-metrics-usage-backfill.md) | run_metrics 用量终局回填（网关逐消息零用量时的计量字段回填与 usage_source 来源标注） | 2026-11-17 00:04 |
| [agent-llm-isolation](agent-llm-isolation.md) | 按 provider 隔离 LLM 凭据与配置目录 | 2026-10-03 04:59 |
| [agent-shutdown-interrupt](agent-shutdown-interrupt.md) | agent 优雅中断与停机协议 | 2026-10-03 04:59 |
| [agent-tool-call-efficiency](agent-tool-call-efficiency.md) | 工具调用效率治理 | 2026-10-03 04:59 |
| [planner-plan-output-discipline](planner-plan-output-discipline.md) | planner-plan 车道输出纪律（逐轮叙述性输出约束，纯文本轮膨胀的提示词层响应；止损判据被审查/修复车道复用） | 2026-11-27 17:55 |
| [review-lane-output-discipline](review-lane-output-discipline.md) | 审查/修复车道输出纪律（code-review/code-fix 模板输出纪律节：工具调用承载、结论先行、同文件发现合并陈述、修改说明随工具调用；无数字上限、连续 3 轮无压降转模型对照处置） | 2026-11-27 17:55 |
| [long-task-foreground-wait](long-task-foreground-wait.md) | 长任务前台等待策略 | 2026-10-03 04:59 |
| [subagent-model-availability](subagent-model-availability.md) | 子代理模型可用性 | 2026-10-03 04:59 |
| [tool-result-stream-detection](tool-result-stream-detection.md) | 工具结果流事件识别 | 2026-10-03 04:59 |
| [turn-limit-lifecycle](turn-limit-lifecycle.md) | 轮次上限与生命周期锚定 | 2026-10-15 01:55 |
| [impl-run-budget-sizing](impl-run-budget-sizing.md) | 实现 run 轮数预算规模推算 | 2026-10-08 02:22 |
| [per-agent-timeout-override](per-agent-timeout-override.md) | 按 agent 类型超时覆盖 | 2026-10-03 04:59 |
| [host-change-governance](host-change-governance.md) | 宿主系统级变更备份登记与失败终态回滚义务告警 | 2026-10-13 23:54 |
