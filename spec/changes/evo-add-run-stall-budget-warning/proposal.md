# 单 run 停滞累计越线 warning 信号

## 背景

单 run 维度的 API 停滞观测数据链已闭合（终态 run_metrics 透传 latency_stall_total_seconds 与 stall_details 明细），但信号面缺「单 run 累计越线」档：现有三条分级路径均不覆盖——单轮 >300 秒且非 success 才升级（core/admin_monitor.py:4651 _check_api_round_stall_escalated，success 豁免）；车道日累计 1800 秒阈值在观测量级（历史峰值 480.7 秒）经验性不可达；单轮 120-300 秒仅落 info 事件行不进信号面。

已发生损失：6 周内 4 起单 run 越线实例全部零告警（10-17 386.1s/57%、11-30 480.7s/86.6%、12-01 impl 308.2s、12-01 code-review 356.3s/68.6%），近 5 天 13 个带停滞 run；大上下文 run 每轮静默白等最长约 6 分钟，运维只能靠每日自省事后翻日志发现。

## 目标

- run 收尾盘点对「累计停滞 >300 秒或占墙钟 >50%」的 run 落 warning 级信号进 admin 信号面，携带 run id、stall_total、墙钟占比；success 终态不豁免本档。
- 60~120 秒停滞轮计入 info 计数（保持无逐轮事件行），消除汇总行与观测盲区。

## 非目标

- 不裁决停滞根因（服务端 prefill 与网关排队两假说并存，证据不足）。
- 不改批次拆分策略与单批次文件数上限（另行评估）。
- 不动既有单轮 >300s 升级档与车道日预算档的阈值语义。