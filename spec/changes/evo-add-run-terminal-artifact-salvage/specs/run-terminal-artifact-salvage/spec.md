# 能力：run-terminal-artifact-salvage —— 判死 run 产物保全与捞回

## 规则

1. maintenance 直调车道 run 以 error 终态收场时，终态路径在删除产物前必须检查产物状态：产物文件存在且含有效内容（summary/waste/mistakes/improvements/resolved 至少一项非空，与零产物硬门 maintenance_runs.py:1611-1617 同一判据）且 `success=False` → 走保全路径。仅「JSON 可解析」不足以判为成品。
2. 保全路径动作：产物文件改名为 `<out>.failed` 同目录留档（run_id 命名；副本已存在时追加 `-<n>` 计数，不覆盖既有留档），返回结果携带 `salvage_path`；失败告警 payload 附「产物已产出未采纳」标记与保全副本路径/读取指引。事件流 Write 物理行号不作为必需项（当前无现成提取助手）。
3. 保全产物不自动进入采纳路径（不写 todo、不推进锚点）；捞回由人工或处置通道直接读取保全副本显式触发，不依赖不存在的「事件流 Write 提取」助手。
4. success 终态行为与零产物 error 硬门（maintenance_runs.py:1611）行为不变。
5. admin 车道：处置内容已由 `AdminDisposition` 返回信封承载，文件删除不构成自省同型的数据丢失；error 终态时原始处置文件同样以 `.failed` 后缀留档（不匹配 `admin_disposition-*.json` 拾取面），`salvage_path` 随返回信封交 admin_monitor 展示，不新增 admin 专用告警通道。

## 验收

- 构造产物已写盘+含有效内容+收尾判死的 run：产物文件以 `<out>.failed` 留存、告警含保全标记与副本路径、台账不被改写；同日重跑判死不覆盖既有留档。
- 构造产物仅可解析但有效内容全空的 run：不触发留档（与零产物硬门同判据）。
- 构造零产物 error run：行为与现状一致（硬门折算失败）。
- 构造 success run：采纳路径与终态清理行为不回归。
