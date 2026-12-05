# 提案：run 判死终态产物保全与捞回通道

## 背景与动机

maintenance 直调车道（self-review、admin）的 run 终态处置以 run 成败为唯一采纳闸门：core/self_review.py:2503-2514 失败分支仅告警+存状态即 return，调度器把 run 返回的回顾产物（`SelfReviewResult` 的 waste/mistakes/improvements/summary/resolved 字段）整体丢弃；core/agent_runner/maintenance_runs.py:1590-1591 在终态路径无条件「读产物→删产物」（成败皆删）。2026-11-29 每日自省在调查完成、回顾 JSON 已写盘且校验通过后撞上收尾 429 判死——610.6 秒/1.98 美元全损、一天回顾缺失，成品只能从归档事件流（review-2026-11-29.jsonl 行 95）人工提取。该收尾判死形态 8 日内已 3 次（11-22/27/29，前两次 0 产物未成全损），任一高完成度 run 撞上收尾失败即重复全损，而框架侧保全只需在删除前分流（data 已在内存、文件在盘）。

## 目标

1. run 判 error 后、终态删除产物前增加产物保全检查：产物文件存在且含有效内容（summary/waste/mistakes/improvements/resolved 至少一项非空，与零产物硬门 maintenance_runs.py:1611-1617 同一判据）→ 走「成品保全+捞回提示」路径而非静默废弃。
2. 保全形态：产物文件改名为 `<out>.failed` 同目录留档（run_id 命名，存在即追加计数防同日重跑覆盖），返回结果携带 `salvage_path`；失败告警注明「产物已产出未采纳，见保全副本 <path>」与捞回指引。
3. 保全产物不自动采纳（不写 todo、不推进锚点），捞回由人工/处置通道直接读取保全副本显式触发——对齐 evolution 车道 `.failed` 留档先例与零产物硬门口径。

## 非目标

- 不改 success 终态的采纳路径（_apply_todo_update 现状保留）。
- 不做代码车道泛化（impl/verify/code-fix 产物为 git 提交+worktree 且已有 preservation refs 保全，无同类敞口）。
- 不做失败重试（本 SPEC 只保全不重试；若另立当日退避重试 SPEC，两者按「产物已写盘不进重试」互斥分流）。
- 不新增「从 run jsonl 提取指定 Write content / 计算行号」的扫描助手：当前无现成实现，告警以保全副本路径为准（run jsonl 归档副本仍可人工检索）。
