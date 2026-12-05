# 设计：单 run 停滞累计越线 warning 信号

## 判据落点

- core/admin_monitor.py _check_api_round_stall_escalated（:4651）已遍历终态 run_metrics 行，旁置/扩展「累计档」判据：latency_stall_total_seconds>300 或停滞占墙钟>50%。墙钟须由 run 起止时戳计算（转录行 run_metrics 的 duration_seconds 可为 null，519.175 实测在 daemon 结构化日志 metrics 行）。
- 信号写入：core/admin_store.py merge_signal（:1120），entry 形态参照 _emit_lane_stall_daily_signal（~:4495）；severity=warning。

## 计数口径

- core/agent_runner/latency.py 分级入口（classify_round_stall，STALL_ROUND_WARN_SECONDS=120.0）以下 60~120 秒轮当前零事件零计数：将该区间计入 info 计数（grade_counts），不产生逐轮事件行；汇总行 warning=N info=M 与 run_metrics 透传同步。core/agent_runner/runner.py 收尾段（stats/stall_details 组装 ~:8733-8775）按需小改。

## 阈值依据与豁免

- >300s / >50% 线在 4 起历史实例（386.1s/57%、480.7s/86.6%、308.2s、356.3s/68.6%）当轮全中，且有 12-01 条目先例口径。
- success 豁免不外溢：既有单轮 >300s 档的「非 success 才升级」豁免是该档（事故面）语义；累计档是过程性浪费面，success run 同样消耗墙钟，故不豁免。

## 幂等与噪声控制

- 每 run 仅判一次（终态盘点），重复扫描不重复落信号；去重沿用 admin_store 既有机制。