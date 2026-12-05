# 提案：run 判死终态产物保全与捞回通道

## 背景与动机

maintenance 直调车道（self-review、admin）的 run 终态处置以 run 成败为唯一采纳闸门：fenixd 仓 core/self_review.py:2492-2502 失败分支仅告警+存状态即 return，调度器把 run 内已带回的完整产物数据（SelfReviewResult.data）整体丢弃；core/agent_runner/maintenance_runs.py:1509-1510 在终态路径无条件「读产物→删产物」（成败皆删）。2026-11-29 每日自省在调查完成、回顾 JSON 已写盘且校验通过后撞上收尾 429 判死——610.6 秒/1.98 美元全损、一天回顾缺失，成品只能从归档事件流（review-2026-11-29.jsonl 行 95）人工提取。该收尾判死形态 8 日内已 3 次（11-22/27/29，前两次 0 产物未成全损），任一高完成度 run 撞上收尾失败即重复全损，而框架侧保全只需在删除前分流（data 已在内存）。

## 目标

1. run 判 error 前增加产物保全检查：终态路径删除产物前，若产物已写盘且内容可解析（或已读入内存的 data 非空），走「成品保全+捞回提示」路径而非静默废弃。
2. 保全形态：保留产物文件副本 + 失败告警注明「产物已产出未采纳，见归档 <run_id> Write 行 N」与捞回指引。
3. 保全产物不自动采纳（不写 todo、不推进锚点），捞回走人工/处置通道显式触发——对齐 evolution 车道 partial-accept 先例与零产物硬门口径。

## 非目标

- 不改 success 终态的采纳路径（_apply_todo_update 现状保留）。
- 不做代码车道泛化（impl/verify/code-fix 产物为 git 提交+worktree 且已有 preservation refs 保全，无同类敞口）。
- 不做失败重试（当日退避重试由另一 SPEC add-self-review-same-day-backoff-retry 承载，两边按「产物已写盘不进重试」互斥分流）。