# 设计：单 run 停滞累计越线 warning 信号

## 判据落点

- core/admin_monitor.py _check_api_round_stall_escalated（:4657）已遍历终态 run_metrics 行，旁置/扩展「累计档」判据：latency_stall_total_seconds>300 或停滞占墙钟>50%。墙钟须由 run 起止时戳计算（转录行 run_metrics 行无 duration_seconds 键；519.175 实测在 daemon 结构化日志 metrics 行——终态盘点扫 run jsonl 时以首行/终态行 timestamp 差估算墙钟）；起止时戳不可得或墙钟≤0 时占比档跳过，仅按绝对值档判。
- **评估点顺序（关键约定，防既有短路吞场景）**：既有扫描面有两处 mark seen+continue 短路——升级档不命中短路（`latency_max <= STALL_ROUND_ESCALATE_SECONDS` 即标记 seen 跳过，~:4779-4784）与 success 终态豁免（~:4791-4797）。累计档判据 MUST 在这两处短路**之前**评估（或以独立 seen 集独立判读）：若旁置在短路之后，「单轮均 ≤300s 但累计越线」与「success 且累计越线」两个核心场景会被既有短路静默吞掉，目标 1 失效。既有升级档与入账面的 seen 语义、信号行为均不变。
- 信号写入：core/admin_store.py merge_signal（:1120），entry 形态参照 _emit_lane_stall_daily_signal（:4504）；新 signal_type 独立命名 `run_stall_budget_warning`（merge_signal 键含 signal_type，与既有 api_round_stall_escalated / lane_stall_daily_budget 各自成条、互不覆盖）；severity="warning" 为信号面新档——不在 HUMAN_SEVERITIES（core/admin_store.py:114，仅 critical/major 进人工队列）内，即 warning 属留痕告警、不唤起人工待处理队列，符合本档定位。

## 计数口径

- core/agent_runner/latency.py 分级入口（classify_round_stall，STALL_ROUND_WARN_SECONDS=120.0）以下 60~120 秒轮当前零事件零计数：将该区间计入 info 计数（grade_counts），不产生逐轮事件行；汇总行 warning=N info=M 与 run_metrics 透传同步。
- **60~120s 区间旁路计数，不进 classify_round_stall**：该函数与 streak 口径（遇 ≤120s 样本重置、连续 ≥2 轮打 warning）只服务既有 120s 以上分级；若把 60~120s 样本放进分级入口，60~120s 连续样本会把既有「孤立 120~300s 轮」的 streak 续上、产生既有语义外的逐轮 warning 行。故实现为调用点（core/agent_runner/runner.py 逐轮段，grade_counts 累加处 ~:8244-8255，样本采集门 ~:8167）旁路计数——round_seconds 落 60~120 区间直接 `grade_counts["info"] += 1`，classify_round_stall 与既有分级口径零改动；收尾段 stats/stall_details 组装（~:8849-8876，stall_details 明细按 LATENCY_STALL_SECONDS=60s 统计线已含 60~120s 样本）作收尾一致性核对源。
- info 计数口径扩容说明：info 档自此同时容纳「孤立单轮 120~300s」与「60~120s 轮」两种形态；汇总行消费方按总量读，不区分形态。

## 阈值依据与豁免

- >300s / >50% 线在 4 起历史实例（386.1s/57%、480.7s/86.6%、308.2s、356.3s/68.6%）当轮全中，且有 12-01 条目先例口径。
- success 豁免不外溢：既有单轮 >300s 档的「非 success 才升级」豁免是该档（事故面）语义；累计档是过程性浪费面，success run 同样消耗墙钟，故不豁免。

## 幂等与噪声控制

- 每 run 仅判一次（终态盘点），重复扫描不重复落信号；累计档用独立信号面判读（见「评估点顺序」约定，不与升级档共用 seen 短路点），落盘去重沿用 admin_store 既有 merge_signal 键机制。
