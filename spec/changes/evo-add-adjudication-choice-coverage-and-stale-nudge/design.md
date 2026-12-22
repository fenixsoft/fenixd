# 设计：升级告警裁决覆盖与超时催办

> **行号口径**：主树存在并发改动，本文定位以符号/函数名为准，行号仅作评审时点参考。

## 改动点（单仓：Fenix Harness）

1. core/dashboard/data/adjudication_choices.py：新增两个选项组常量（对齐 `_REVISE_SCENARIO_REVERIFY` / `_ARCHIVE_UNTRACKED_STRAY` 形态）并汇入 `_ADJUDICATION_REGISTRY`：
   - `env_fix_receipt_unverified`（ESCALATION，记录带 spec）：`env_fix_confirm_resolved`（action `ignore`，spec_scoped=True，destructive=False）/ `env_fix_reenv_reverify`（action `reset_verification`，spec_scoped=True，destructive=False）；均 risk_tier=state-advance。
   - `verify_regression_missing`（SIGNAL，spec=None）：`disable_regression_lane` / `draft_minimal_regression` / `waive_regression_missing`，spec_scoped=False，action 与 id 同名（新动词），risk_tier=state-advance；desc 注明「根治件落地后摘除」的过渡 shim 让位关系。
   - 新选项 id 避开存量跨桶 id；同 id 跨桶 action/spec_scoped/destructive/requires_payload/risk_tier 五元语义 MUST 一致（import 期 `_assert_registry_consistency` fail-fast）。
   - `SIGNAL_CHANNEL_SIGNAL_TYPES`（现仅 `build_artifact_paths_missing`）同步补 `verify_regression_missing`——该常量是「SIGNAL 记录选项由 Administrator 契约消费」的通道说明，保持与实际通道一致（无运行期消费者，但由 tests/test_adjudication_choices.py 断言钉死）。
   - `ADMIN_CHAIN_EXCLUDED_CHOICE_IDS` 补 `disable_regression_lane` / `waive_regression_missing`（项目级持久静默属人类拍板面，类比 grant_env_exemption）；链上 Admin 对 verify_regression_missing 仅可选 `draft_minimal_regression`。
2. core/dashboard/data/admin_actions.py：
   - `VERIFY_CHAIN_SIGNAL_TYPES` 补 `env_fix_receipt_unverified`——否则 `reset_verification` 在显式 signal_type 分支被拒，`env_fix_reenv_reverify` 形同虚设。
   - `execute_adjudication_choice` 动作映射新增三个非作用域动词：
     * `disable_regression_lane`：原子写项目 `.fenix/regression_lane.json`（`{"mode":"disabled","reason":…,"created":…}`），仅留痕+关告警；删除该文件即恢复。
     * `draft_minimal_regression`：按 evidence「项目名=」与 project_root 名匹配、取 created 最新一条未 handled 的 verify_regression_missing 记录清 `escalated` 标记（`store.update_records`；MUST NOT 批量清历史记录，防重投风暴），下一轮 `_detect_family_explosion` 重投 Administrator，走既有 `SIGNAL_RECOMMENDATION` 补段流程。
     * `waive_regression_missing`：写同一 marker 文件 `{"mode":"waived",…}`，契约守卫把缺失 regression 段视同已豁免。
     未知 action 仍走既有「无执行器映射」拒绝；执行失败返回 ok=False，告警保持未处理。
3. core/code_fix.py：回归契约守卫（`contract.regression is None` 分支）在发信号前读取 `.fenix/regression_lane.json`——mode=disabled 只跳过 verify_regression_missing 发射（守卫 fail-closed 语义不变）；mode=waived 视同 regression 段已满足（不发射、不阻断批次）；文件缺失/损坏 fail-open 按原行为。
4. core/admin_monitor.py：
   - 24h 附载挂 `_invoke_administrator`（自动检测与手动 invoke 全覆盖）：对 signal 做拷贝后附载，MUST NOT 就地改写调用方 dict；扫描源 `store.read_all()`，过滤 kind∈(ESCALATION, SIGNAL)、未 handled、created 龄期≥24h，按龄期降序取至多 5 条，把摘要与 `choices_for` 结果追加进拷贝的 evidence（单条截断防 prompt 撑爆）。chain 派发走 escalation_chain.py 直调 `run_administrator`，不在本附载范围（非目标）。
   - 72h 升档在 `run_once` 的周期巡检段执行，不在告警写入时：`store.update_records` 对龄期≥72h、未 handled、severity=major 且无 `stale_severity_bumped_at` 的记录置 severity=critical 并写 marker；critical 不变、warning/minor/info 不动，marker 防重复。
   - 不改变 `_detect_family_explosion` 既有摄取语义（它只遍历 kind=SIGNAL）。
5. core/self_review.py：`UNHANDLED_ESCALATION_AGING_HOURS` 与 `_unhandled_escalation_aging` 作为口径单源导出（或供 monitor 带 kind 参数复用）；自省摘要渲染行为不变。注意该助手只过滤 kind=ESCALATION，SIGNAL 类由 monitor 侧扫描补足，MUST NOT 为迁就催办改其过滤面。

## 机制事实（实测，2026-12-05）

- 写侧 choices 快照单点在 core/pm_engine/family.py 的 `_send_human_escalation_alert`（`choices_for` 调用），且仅覆盖 kind=ESCALATION；直接 `store.append` 的 env_fix_receipt_unverified 不在该单点，其选项由读侧 `_with_registry_choices`（core/dashboard/data/admin_alerts.py）在告警区渲染与 alert-resolve 回退时注入，下拉与一键收口可达。
- verify_regression_missing 写 kind=SIGNAL（core/code_fix.py `write_regression_signal`），不入告警区（`_unhandled_records` 仅 ESCALATION）；其选项消费面是 Administrator 注册表契约（agents/administrator.md）与本次 24h 附载，不是 Dashboard 下拉；注册后不自动携带进记录。
- core/admin_auto_exec.py 的判据②只自动执行 reversible-experiment 档，state-advance 标注天然不进自动执行。
- 龄期数据源 `_unhandled_escalation_aging`（core/self_review.py）只收 kind=ESCALATION，不能直接服务「信号类」；monitor 侧按 kind 集自扫。
- 告警存储支持周期改写：`AdminStore.update_records`（core/admin_store.py）；人工队列严重度集合 `HUMAN_SEVERITIES=("critical","major")`。
- Administrator 唤起单点 `_invoke_administrator`（core/admin_monitor.py）；链派发另有 escalation_chain.py 直调 `run_administrator`，不在本 SPEC 改动面。

## 风险

- prompt 体积：附载上限 5 条、单条摘要截断；只写 signal 拷贝，不污染调用方 dict。
- 升档范围：72h 只做 major→critical，critical 与 warning/minor/info 不动——避免 warning 升 major 后意外进入 HUMAN_SEVERITIES 人工队列造成告警洪泛。
- marker 持久静默：`.fenix/regression_lane.json` 属显式人工豁免，desc 写明恢复方式（删除文件）；根治件落地后连同选项摘除。
- draft_minimal_regression 重投：清 escalated 后下一轮重投一次，成功补段后 pre-probe（`_preprobe_signal_satisfied`）自动闭环；若补段失败则回归正常信号节流，不形成每轮风暴。
- verify_regression_missing 三选与将来根治件的让位：desc 注明过渡 shim，根治件归档后可安全摘除注册（摘除不影响已 resolve 记录）。
