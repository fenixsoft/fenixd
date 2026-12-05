# 告警台账闭合联动通路（disposition 闭合面）

<!-- knowledge: capability=alert-lifecycle-closure rev=1
     sources=spec/changes/evo-alert-disposition-closure-linkage -->

告警台账（`.fenix/admin_alerts.json`）三类记录的闭合通路总装：escalation 与 signal 具备软删除/归档联动、周期自动闭环与指纹核销面；disposition（aging 升级产物与 admin 处置留痕）的闭合只走本页界定的链路触发面——处置审计本体不开放无差别改写，任何闭合动作可按 close_cause/署名回溯。

## 规则

**总纲：disposition 只走链路触发面**

- disposition 记录的自动写回面由三条链路触发通路构成：处置收尾联动（按 admin_run_id）、滞留对账（按 admin_run_id 分组）、指纹收编关联收口（按命中指纹链）；另有一个人工子集出口（aging 痕人工清账）。链路关联不上的条目逐位保留，保守侧代价是继续悬置而非误吞真问题。
- 全部联动闭合必须留痕（close_cause / handled_at / resolve_note 注记），不静默删改记录本体，不覆盖已 handled 条目。close_cause 三分审计口径：随处置收口 `closed-by-disposition`（run 收尾联动触发）、对账补齐 `closed-by-sibling-reconcile`、条件族自动闭环无 close_cause。

**disposition-aging 子集人工清账**

- aging 升级产物子集（actor=aging-watch 且 action_taken 以 `aging-escalated:` 开头）可经 dashboard「标记已处理」人工端点闭合——mark_handled 的匹配条件覆盖该子集，dashboard 既有端点即通、无需新端点。其余 disposition 记录对人工端点只读，仅可经链路触发面闭合。

**处置收尾联动（按 run 组收口）**

- admin 处置收尾 result ∈ (resolved, partially-resolved) 时，按 admin_run_id 联动闭合同 run 组全部 disposition（pending 处置中标记与终态处置记录一并收口），写 close_cause=closed-by-disposition。触发点必须位于终态 DISPOSITION 落盘（append_admin_final）之后，同组终态记录才可被一并纳入；无 admin_run_id 的记录不纳入本通路。

**既有滞留链幂等对账**

- 巡检每轮执行一次滞留对账：按 admin_run_id 分组，组内存在 result ∈ (resolved, partially-resolved) 的终态记录时，关闭该组全部未 handled 的 disposition（pending 与终态记录本体），写 close_cause=closed-by-sibling-reconcile——run 收尾联动只作用于收尾时刻，已完成历史 run 的滞留由本对账补齐。
- 组内终态仅 failed/escalated（人工仍需知情）或无终态兄弟的在飞组逐位保留；已 handled 条目不动，对账重复运行零写回（文件 mtime 不变）。

**指纹收编关联收口**

- 散件 WIP 指纹收编入库（本轮命中 signal 的文件集被基线后提交覆盖且工作区 clean）时，与命中指纹链关联的未处理 disposition 条目随批收口或注记，注记携带覆盖提交 SHA 并保留人工追认位。关联键显式限定：aging 痕经 disposition.alert_id → 同族 escalation →「指纹=」evidence token 回溯到本轮命中 signal；admin pending/终态痕无 alert_id，归处置收尾联动与滞留对账按 admin_run_id 收口，不纳入指纹链。
- disposition 不独立判定覆盖，只作跟随候选（无 fingerprint_files 文件集）；核销写回的 kind 门放宽仅对调用方显式传入、经关联链校验的本批 id 生效，非 aging 子集的 disposition 留痕本体维持无差别只读。

**aging 升级器终态预检**

- aging 升级器在年龄计算前核验关联主体 spec 存在且未终态（TERMINAL_SPEC_STATUSES 同口径）：主体已终态即跳过升级，并静默闭合该告警名下由 aging 派生且未处理的 DISPOSITION 痕迹（按 alert_id=源告警 id + actor=aging-watch + action_taken 前缀定位），不产生新的升级加码。
- 主体终态不自动关闭源 escalation/signal——源告警是否仍需人工判断不由终态单独决定。关联 spec 缺失 / None / global 视为「无法确认」，维持既有升级行为，不误跳过。

**SPEC 归档通道联动**

- SPEC 归档（archive_spec）成功路径联动关闭关联 escalation/signal 告警，关闭谓词与软删除通道共用（close_alerts_for_deleted_spec：spec 名精确匹配、双 kind、global 条目跳过）；归档通道写独立署名 SPEC_ARCHIVED_BY（`spec-archived`）与独立注记，禁止写「已软删除」文案——审计不得把归档误读为软删除。bin/fenix_archive 手工归档成功路径同判据接入。归档与软删除的通道判别指纹见 [SPEC 软删除与告警台账一致性](spec-softdelete-alert-linkage.md)。

## 代码锚点

- 闭合 API 与署名常量：`core/admin_store.py`（`close_dispositions_for_run`、`close_dispositions_with_resolved_siblings`、`close_aging_disposition_traces`、`mark_handled` aging 子集放宽、`CLOSED_BY_DISPOSITION` / `CLOSED_BY_SIBLING_RECONCILE` / `SPEC_ARCHIVED_BY` / `AGING_ESCALATED_ACTION_PREFIX`、`close_alerts_for_deleted_spec` 归档署名复用）
- 触发面：`core/admin_monitor.py`（`_invoke_administrator` 收尾闭合块在 append_admin_final 之后联动、scan_once 每轮挂滞留对账）
- 升级器预检：`core/admin_auto_exec.py`（`_maybe_aging_escalate` 年龄计算前的 `_spec_status_terminal` 预检与 aging 痕静默闭合）
- 归档联动：`core/dashboard/data/spec_archive.py`（`_close_linked_alerts` 通道参数双形态）、`bin/fenix_archive.py`（archive_change 成功路径同判据）
- 指纹关联收口：`core/worktree_manager/stray_wip.py`（候选收集并入未处理 disposition、aging 痕 alert_id→escalation→token 跟随关联键）
- 守卫测试：`tests/test_alert_disposition_closure.py`（aging 子集清账与只读反例、收尾联动含落盘次序断言、对账幂等零写回、指纹关联收口与保留反例、终态预检、归档署名区分）

## 溯源

- 2026-12-05 evo-alert-disposition-closure-linkage（spec/changes/evo-alert-disposition-closure-linkage/） — 新建本页：补全 disposition 闭合通路矩阵（aging 子集人工清账、处置收尾按 run 组联动 closed-by-disposition、既有滞留幂等对账 closed-by-sibling-reconcile、指纹收编关联收口、升级器主体终态预检与 aging 痕静默闭合〔不关源告警〕、归档通道 SPEC_ARCHIVED_BY 独立署名联动）；废除「归档通道不联动」边界与「disposition 不属指纹核销候选面」边界
