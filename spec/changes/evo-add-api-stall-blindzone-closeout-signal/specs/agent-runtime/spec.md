# 能力：agent-runtime —— API 停滞盲区档收尾信号

## 规则

1. run 收尾（终态落账）时，若单 run 累计停滞 >300 秒或停滞占墙钟 >50%，必须发出 warning 级 admin 信号（signal_type 登记 core/admin_monitor.py 既有登记表），payload 含 run 名、累计停滞秒数、占墙钟比、停滞轮清单。
2. 该收尾档对 success 终态不豁免。它与既有 api_round_stall_escalated（单轮>300 秒升级、success 豁免，core/admin_monitor.py:4668）是两个独立档：前者表达「曾停滞但正常完成、无处置意图」，本档表达「整 run 大比例时间在无产出等待、需要人看到」。
3. 单轮停滞时长在 60~120 秒区间的轮次计入收尾汇总的 info 桶计数（既有 grade_counts 体系），不改变 warning / warning-escalated 分级。
4. 车道级日累计阈（admin.lane_stall_warn_minutes）语义不变。

## 验收

- 构造多轮 64~118 秒停滞、无单轮≥120 秒的 run：收尾 warning 发出，info 计数等于停滞轮数。
- 构造 2026-11-27 形态（累计 140.8 秒、占墙钟 34.1%）：不触发收尾 warning。
- 既有汇总行格式契约（tests/test_run_latency_stats.py 中 warning=0 info=1 存量断言）同步更新后全量测试绿。