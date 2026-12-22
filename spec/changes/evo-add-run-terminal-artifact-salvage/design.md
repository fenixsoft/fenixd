# 设计：判死 run 产物保全与捞回

## 改动点（单仓：Fenix Harness）

1. core/agent_runner/maintenance_runs.py `run_self_review`（:1403）终态路径：:1590-1591 的「读→删」之间插入分流——`data` 含有效内容且 `success=False` 时，先把产物改名留档再删原路径。
   - 有效内容判据与零产物硬门 :1611-1617 同源（summary/waste/mistakes/improvements/resolved 至少一项非空）。为免两套谓词漂移，实现时把 :1593-1601 的 `resolved` 归一化上移到删除前，或抽出共享谓词 `_self_review_has_content(data)` 供留档与硬门共用。
   - 留档形态复用 evolution 先例 `_archive_failed_evolution_out`：`out_path` 改名为 `<out>.failed`（同目录、run_id 命名），改名后原路径 `_delete_self_review_out`（:1675，`unlink(missing_ok=True)`）幂等空转。副本已存在时追加 `-<n>` 计数，防同日重跑覆盖既有留档。
   - `SelfReviewResult` 新增 `salvage_path: str = ""` 字段携带实际副本路径（改名失败/未触发时为空串）。
2. core/self_review.py 失败分支（:2503-2514）：`_record_failure_alert`（:3671）增加可选 `salvage_path` / `run_id` 形参，把「产物已产出未采纳」标记与副本路径写入告警 `description` / `evidence` / `recommended_action`；`_save_state(advance_anchor=False)` 不推进锚点现状保留。
   - 告警为 warning 级、写入即 `mark_handled`（:3713-3715），不进人工待处理队列；因此副本路径同时写入 `evidence` 与 `recommended_action`，并在下一轮自省对失败 run 的聚合样本中可检索，不新增推送通道。
   - **不做事件流行号**：当前无「从 run jsonl 提取指定 Write content / 计算其物理行号」的现成助手（`_salvage_evolution_out` 只合并 `<out>.parts` 分片，`_archive_failed_evolution_out` 只改名留档），本 SPEC 不新增该扫描，捞回指引以保全副本路径为准；run jsonl 归档到 `.fenix/runs/archive/` 后仍可人工检索。
3. admin 车道同型坐标一并处理：读 :781、删除 :907。**取证定位**：admin 处置内容已在 :905-906 注释与 :963-990 的返回信封中透传进 `AdminDisposition`，文件删除本身不构成自省同型的「成品丢失」；本 SPEC 对 admin 只做取证性原始文件留档——`success=False` 且处置文件可解析非空时，同样改名 `<disp>.failed` 留档（`.failed` 后缀不匹配 `ADMIN_DISPOSITION_GLOB="admin_disposition-*.json"`，不会进入既有拾取面），`AdminDisposition` 新增 `salvage_path` 字段经 `to_dict`（:305-323）交 admin_monitor 展示面呈现，不自造 admin 专用告警通道。
4. core/agent_runner/result_gate.py 结果契约：`SelfReviewResult`（:326）与 `AdminDisposition`（:239）各增 `salvage_path: str = ""`（缺省空串，存量构造零迁移）；`AdminDisposition.to_dict` 增该键。
5. tests/test_daily_self_review.py：扩展现有 out 文件生命周期用例（:785/:799/:818）——判死留档、告警含保全路径、台账零改写、零产物不触发留档、success 采纳与终态清理不回归五例，另补同日重跑副本不覆盖用例。

## 复用先例

- `_archive_failed_evolution_out`（maintenance_runs.py:3128-3149，调用点 :2988-2997）：失败现场 `.failed` 同目录改名留档，并把路径拼进 error 文案——本设计的直接形态先例。
- `_salvage_evolution_out`（:3152-3216）：`<out>.parts` 分片合并；**不是**事件流 Write 提取，本 SPEC 不依赖该函数。
- 零产物硬门（:1602-1630）：有效内容判据单源（本 SPEC 与其共用，不另立弱于硬门的「可解析即可」谓词）。

## 风险

- 留档堆积：副本在 `.fenix/` 下、run_id 命名、每失败 run 至多一份；框架侧无自动清理（与 evolution `.failed` 留档同口径，maintenance_runs.py:3136-3139 明示「无自动清理与保留期，由外部运维按需清理」），量级=失败 run 数，极低频。design 不声称该副本受 runs 归档保留策略覆盖（它不在 `runs/` 下）。
- 误采纳风险已由规则 3 排除（不自动采纳；「JSON 合法✓」不作为内容真值依据，判据复用有效内容硬门）。
- 同日重跑覆盖：副本存在即追加 `-<n>` 计数，不覆盖既有留档（`_unique_self_review_run_id` :1371-1400 只探测原 out 与 runs jsonl，无法防此碰撞，需留档侧自守）。
