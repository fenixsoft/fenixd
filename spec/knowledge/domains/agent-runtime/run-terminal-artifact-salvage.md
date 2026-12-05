# run 判死终态产物保全与捞回

<!-- knowledge: capability=run-terminal-artifact-salvage rev=1
     sources=spec/changes/evo-add-run-terminal-artifact-salvage -->

maintenance 直调车道（每日自省、admin 处置）的 run 以 error 终态收场时，在终态删除产物前把已产出的成品留档保全并指路——防止「产物已写盘且校验通过、仅收尾判死」的整轮成果随终态清理一并丢失。

## 规则

- **保全触发判据（与零产物硬门同源）**：终态路径在删除产物前检查——`success=False` 且产物文件存在且含有效内容（summary/waste/mistakes/improvements/resolved 至少一项非空）→ 走保全路径。有效内容判据与零产物硬门共用同一谓词（单源，不另立弱于硬门的口径）；仅「JSON 可解析」不足以判为成品。零产物 error run 照既有硬门折算失败、不触发留档。
- **保全动作（留档形态）**：产物文件改名为 `<out>.failed` 同目录留档（run 实例名命名），改名后原路径删除幂等空转；副本已存在时追加 `-<n>` 计数，不覆盖既有留档（防同日重跑覆盖）。留档策略与 evolution 车道产物留档同口径：框架侧无自动清理与保留期，量级=失败 run 数（极低频），清理归外部运维；留档副本不在 runs/ 归档保留策略覆盖面内（不在 runs/ 目录下）。
- **捞回信封（salvage_path）**：`SelfReviewResult` 与 `AdminDisposition` 各携带 `salvage_path` 字段（缺省空串，未触发或改名失败时为空；存量构造零迁移），`AdminDisposition.to_dict` 输出该键交 admin_monitor 展示面呈现。
- **不自动采纳（自动化边界）**：保全产物不进入采纳路径——不写 todo、不推进锚点、自省台账零改写；捞回由人工或处置通道直接读取保全副本显式触发。自省失败分支的失败告警（warning 级、写入即 mark_handled，不进人工待处理队列）在 description/evidence/recommended_action 附「产物已产出未采纳」标记、副本路径与读取指引；副本路径在下一轮自省对失败 run 的聚合样本中可检索，不新增推送通道。
- **success 与零产物行为不变**：success 终态照常走采纳路径与终态清理；零产物 error 硬门折算失败的行为不变。
- **admin 车道取证性留档**：admin 处置内容已由 `AdminDisposition` 返回信封承载，处置文件删除不构成自省同型的成品丢失——error 终态且处置文件可解析非空时，原始处置文件同样改名 `<disp>.failed` 留档（取证定位用）；`.failed` 后缀不匹配 `ADMIN_DISPOSITION_GLOB`（`admin_disposition-*.json`）拾取面，不会被 admin_monitor 当新处置拾取；不新增 admin 专用告警通道。
- **不做事件流行号提取**：框架不提供「从 run jsonl 提取指定 Write content / 计算物理行号」的扫描助手，捞回指引一律以保全副本路径为准；run jsonl 归档到 `.fenix/runs/archive/` 后仍可人工检索。

## 关键行为

两车道终态路径共用同一分流单点：`run_self_review`（自省）与 admin 处置的「读产物→删产物」之间插入保全检查——有效内容且判死 → 调 `_archive_failed_artifact` 改名留档 → `salvage_path` 进返回信封 → 自省侧失败告警附捞回指引 / admin 侧经展示面呈现。留档是尽力而为语义：改名失败（OSError）静默跳过（salvage_path 空串），不阻断终态收尾。

## 代码锚点

- 主实现：`core/agent_runner/maintenance_runs.py`（`_archive_failed_artifact` 留档单点、run_self_review 终态分流、admin 处置终态分流）
- 结果契约：`core/agent_runner/result_gate.py`（`SelfReviewResult`/`AdminDisposition` 的 `salvage_path` 字段与 `to_dict` 键）
- 告警消费：`core/self_review.py`（失败分支读取 `salvage_path`、`_record_failure_alert` 保全标记与捞回指引）
- 守卫测试：`tests/test_daily_self_review.py`（判死留档、告警含保全路径、台账零改写、零产物不触发留档、success 采纳与终态清理不回归、同日重跑副本不覆盖六例）

## 溯源

- 2026-12-05 evo-add-run-terminal-artifact-salvage（spec/changes/evo-add-run-terminal-artifact-salvage/） — 新增本能力：maintenance 直调车道终态「读→删」之间插入产物保全分流（判据与零产物硬门同源单谓词、`<out>.failed` 同目录留档 `-<n>` 防覆盖、`salvage_path` 双信封字段、失败告警保全标记与捞回指引、admin 取证性留档不进拾取面、留档不自动采纳不自动重试）（动因实证：2026-11-29 每日自省调查完成、回顾 JSON 已写盘且校验通过后撞收尾 429 判死——610.6 秒/$1.98 全损、一天回顾缺失只能从归档事件流人工提取，该收尾判死形态 8 日内 3 次）
