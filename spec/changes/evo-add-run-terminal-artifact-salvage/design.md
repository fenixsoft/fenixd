# 设计：判死 run 产物保全与捞回

## 改动点（单仓：fenixd）

1. core/agent_runner/maintenance_runs.py run_self_review（:1304）终态路径：:1509-1510 的「读→删」之间插入分流——data 非空且 success=False 时保留文件副本（run_id 命名）并在返回结果携带保全元数据（run_id、归档事件流行号）；admin 车道同型坐标（:702 读/:711 硬门/:828 删）一并处理。
2. core/self_review.py 失败分支（:2492-2502）：告警 payload（_record_failure_alert :3655）附保全标记与捞回指引（归档路径+行号+提取命令形态）；_save_state 不推进锚点现状保留。
3. tests/test_daily_self_review.py：扩展现有 out 文件生命周期用例（:785/:799/:818）——判死保留副本、告警元数据、台账零改写三例；零产物与 success 行为回归。

## 复用先例

- evolution 车道部分采纳：maintenance_runs.py:2648 起 run_evolution 与 _salvage_evolution_out——「从归档事件流提取 Write content」的现成实现形态。
- 零产物硬门：maintenance_runs.py:1530-1546——「有产物才算工作发生」的既有口径，保全通道与其共享「产物在即有价值」的判定基础。

## 风险

- 保全文件堆积：副本带 run_id 命名且每 run 至多一份，配合既有 runs 归档保留策略；量级=失败 run 数，极低频，不设额外清理。
- 误采纳风险已由规则 3 排除（不自动采纳，「JSON 合法✓」不作为内容真值依据）。