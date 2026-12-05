# 提案：补齐 API 停滞盲区档收尾信号

## 背景与动机

agent 车道 run 的 API 停滞观测链现有四道面：单轮统计线 60 秒（LATENCY_STALL_SECONDS，core/agent_runner/latency.py:23）、单轮分级入口 120 秒（STALL_ROUND_WARN_SECONDS，latency.py:36）、单轮升级线 300 秒（STALL_ROUND_ESCALATE_SECONDS，latency.py:43）、车道级日累计阈 30 分钟（admin.lane_stall_warn_minutes，core/admin_monitor.py:4346）。四道面之间存在两类盲区：

1. 单轮盲区：60~120 秒的停滞轮只进统计行、不进任何分级——core/agent_runner/runner.py 的分级与 grade_counts 计数被「>120 秒」门控（`if _sb_sample > STALL_ROUND_WARN_SECONDS`，评审实测 :8192 起；行号随树漂移，以符号检索为准），60~120 秒样本不进 info 也不进 warning 桶。
2. run 收尾盲区：只要没有单轮≥120 秒或≥300 秒样本、且车道日累计不到 1800 秒，一个 run 即便累计停滞占墙钟九成，信号面（warning/info 计数与 admin 告警）也完全不可见。

实证（2026-11-29，dsh-plugins code-review-1795971797）：555.3 秒墙钟中累计停滞 480.7 秒（86.6%），6 轮停滞全部 64.5~117.5 秒，run 以 success 收尾、warning=0 info=0、admin 台账零停滞类信号。近 4 天盲区形态至少 3 例（11-26 累计 322.6 秒/42.7%、11-27 140.8 秒/34.1%、11-29 480.7 秒/86.6%），合计约 944 秒纯等待无任何信号。

## 目标

1. run 收尾时按单 run 累计停滞秒数与停滞占墙钟比打 warning 信号（阈值 300 秒 / 50%，标定见 design.md）。
2. 60~120 秒停滞轮计入收尾汇总的 info 桶计数，不再静默。
3. 信号在位积累数轮数据后，再评估评审车道上下文瘦身或大请求分片（不在本 SPEC 范围，留待数据）。

## 非目标

- 不改变既有单轮 120/300 秒分级线与升级语义。
- 不做停滞根因归因（服务端长上下文 prefill 与网关排队两假说仍开放）。
- 不动评审车道 payload 结构。
- 与相邻 SPEC 划界：evo-add-api-stall-request-detail（停滞归因证据字段）与 evo-stall-signal-archive-scan-reconciliation（既有信号归档对账）**均已实现落地**（评审实测 tasks 7/7、6/6 勾选，代码已在树），对本 SPEC 是顺序基线而非并发冲突；文件面有顺序重叠——latency.py/runner.py 与前者、admin_monitor.py 与后者——本 SPEC 在其落地代码之上叠加，均不动阈值面；评审时须互引划界。