# 设计：API 停滞盲区档收尾信号

## 数据源

终态 run_metrics 行已含 latency_stall_total_seconds 与 duration_s（runner.py 终态转录行 _metrics_line 实测键名——run 状态记录侧另有 duration_seconds 字段，两者不同面勿混用），并含逐停滞明细 stall_details（evo-add-api-stall-request-detail 1.4 已落地，可直接作收尾信号 payload 的停滞轮清单数据源）；收尾检测与既有 _check_api_round_stall_escalated（core/admin_monitor.py:4657 起，:2531 巡检节拍调用点）同面消费该行，无需新埋点。文中行号为 2026-12-05 评审实测，随树漂移以符号检索为准。

## 改动点

1. core/agent_runner/latency.py：新增收尾盲区判定纯函数（输入 stall_total、duration、停滞轮时长列表；输出是否命中盲区档），常量 300 秒 / 50%；60~120 秒档位常量与 info 计数规则。
2. core/agent_runner/runner.py：60~120 秒样本的 info 桶递增 MUST 落在样本完成点（`_sb_sample > LATENCY_STALL_SECONDS` 的 stall_details 追加点，评审实测 :8167-8168，独立于 >120 秒告警分支）——60~120 秒样本本就不进 `>STALL_ROUND_WARN_SECONDS` 分支（评审实测 :8192 起），在分支内加计数永不可达；不动 ≥120 秒既有分级路径与分支内「遇 ≤120s 样本重置 streak」语义；汇总行发射处（format_latency_summary 调用，评审实测 :8880 附近）补输出单 run 累计停滞占墙钟比——新段沿用既有「键在场才追加、缺键回退历史形态」append-only 契约（latency.py format_latency_summary docstring），比值由 runner 侧以终态时长计算后经 stats/参数传入，保证 bin/analyze_run_latency.py 与 tests/test_api_stall_request_detail.py 的行形态断言零破坏（后者为子串断言，容受尾部追加段）。
3. core/admin_monitor.py：新增收尾盲区检测函数（与 _check_api_round_stall_escalated 并列、挂同一巡检节拍调用点 :2531；扫描面沿用其已落地的双源口径——顶层 ∪ archive/、48h 新鲜度界，evo-stall-signal-archive-scan-reconciliation 1.1；不复用其 success 豁免分支）；命中经 merge_signal 落账，dedup 语义沿用 api_round_stall_escalated——spec=null 以 base run_id 进 hash 位、单 run 至多一条、同 run 复检仅刷 last_seen，MUST NOT 每巡检轮对新发；signal_type 进既有登记表（severity 映射与处置指引文案，评审实测 :480/:605 附近）。

## 阈值标定

- 300 秒绝对线 / 50% 比值线：11-26（322.6 秒/42.7%）与 11-29（480.7 秒/86.6%）应触发，11-27（140.8 秒/34.1%）不触发；绝对线兜长 run、比值线兜「总时长短但占比高」的小 run。
- 与 2026-10-17 起在档的停滞占比系列（57%~90.7%）对照，本档对其中绝大多数窗口轮命中（该对照系列出自观测台账留痕，spec/ 内无可复核原文——标定以 proposal 三例 dated 实证为准）。

## 风险

- tests/test_run_latency_stats.py 现存断言锁定汇总行契约（warning=0 info=1 孤立降级形态，评审实测 :726 附近），info 计数语义变化须同步该断言与 tests/test_api_stall_signal_grading.py、tests/test_api_stall_disposition.py 三处契约测试；tests/test_api_stall_request_detail.py 锁定汇总行 stall_total/stall_bytes 段渲染（子串断言、容受尾部追加），新段落在其后即可零改动（已列入 Deliverables reference）。
- success 豁免的突破是显式设计决定（spec.md 规则 2），须与 evo-add-api-stall-disposition-closeout 的原始意图（success run 无处置意图）在评审中区分：本档是「可见性」信号，不携带重试/重派意图。