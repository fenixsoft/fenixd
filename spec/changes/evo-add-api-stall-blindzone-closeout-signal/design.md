# 设计：API 停滞盲区档收尾信号

## 数据源

终态 run_metrics 行已含 latency_stall_total_seconds 与 duration_seconds（fenixd.log 终态汇总行实测字段），收尾检测与既有 _check_api_round_stall_escalated（core/admin_monitor.py:4668）同面消费该行，无需新埋点。

## 改动点

1. core/agent_runner/latency.py：新增收尾盲区判定纯函数（输入 stall_total、duration、停滞轮时长列表；输出是否命中盲区档），常量 300 秒 / 50%；60~120 秒档位常量与 info 计数规则。
2. core/agent_runner/runner.py：8033 行起的分级门控分支内为 60~120 秒样本补 info 桶递增（不动 ≥120 秒既有路径与 8038 行的重置语义）；汇总行发射处（format_latency_summary 注入，8721 行附近）补输出累计停滞占墙钟比。
3. core/admin_monitor.py：新增收尾盲区检测函数（与 _check_api_round_stall_escalated 并列，不复用其 success 豁免分支）；signal_type 进既有登记表（479 行 severity 映射、605 行处置指引文案）。

## 阈值标定

- 300 秒绝对线 / 50% 比值线：11-26（322.6 秒/42.7%）与 11-29（480.7 秒/86.6%）应触发，11-27（140.8 秒/34.1%）不触发；绝对线兜长 run、比值线兜「总时长短但占比高」的小 run。
- 与 2026-10-17 起在档的停滞占比系列（57%~90.7%）对照，本档对其中绝大多数窗口轮命中，符合 10-17 既有条目「停滞占墙钟过半即应可见」的原始意图。

## 风险

- tests/test_run_latency_stats.py 现存断言锁定汇总行契约（warning=0 info=1 孤立降级形态），info 计数语义变化须同步该断言与 tests/test_api_stall_signal_grading.py、tests/test_api_stall_disposition.py 三处契约测试。
- success 豁免的突破是显式设计决定（spec.md 规则 2），须与 evo-add-api-stall-disposition-closeout 的原始意图（success run 无处置意图）在评审中区分：本档是「可见性」信号，不携带重试/重派意图。