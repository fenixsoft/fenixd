# Spec Delta — adjudication-choices-registry

## ADDED Requirements

### Requirement: verify_repeat_failure 裁决桶

`core/dashboard/data/adjudication_choices.py` 的 `ADJUDICATION_CHOICES` MUST 新增 `signal_type=verify_repeat_failure` 桶，选项集为：

| id | 语义 | 约定 |
|---|---|---|
| `ignore` | 知情确认：确认保持冻结不动作，仅关闭本条告警 | 复用既有 `ignore` 形态（action=ignore / spec_scoped=False / reversible-experiment），跨桶五元组一致 |
| `manual_fixed_reverify` | 人工已修复（含链外人工合回），重置验证重跑 | 按引用复用既有单源常量（reversible-experiment / spec_scoped=True） |
| `force_advance` | 人工拍板跳过重验直接推进收尾 | 按引用复用既有单源常量（state-advance / spec_scoped=True；属人类专属排除集） |
| `abandon` | 撤销丢弃该 spec | 按引用复用 `_ABANDON`（terminal / spec_scoped=True；属人类专属排除集） |

该信号是升级面信号（连续 ≥2 轮同签名验证失败，`core/pm_engine/verification/escalation.py` `maybe_emit_verify_repeat_failure` 经 `escalation_notifier` 发射，链终点 arbiter-escalated 上升为人工裁决包），登记后发射点 `core/pm_engine/family.py` `_send_human_escalation_alert` 的 choices 快照单点自动生效，新上升件 MUST 自动携带该选项集，发射点代码 MUST NOT 需要改动。

选项 id 跨桶出现时 MUST 满足既有 import 期一致性自检五元组（action / spec_scoped / destructive / requires_payload / risk_tier 完全一致）；`force_advance` 与 `abandon` 属 `ADMIN_CHAIN_EXCLUDED_CHOICE_IDS` 人类专属排除集，链上 Administrator 白名单面 MUST 仅见 `ignore` 与 `manual_fixed_reverify`。

#### Scenario: 存量滞留件经登记与读侧回退即时可裁决
- **WHEN** 对 choices 键缺失的存量 `verify_repeat_failure` 告警（如 id=104d1200115c）调用 `POST /api/alert-resolve` 提交 `choice_id=manual_fixed_reverify`
- **THEN** 不再返回「不可人工裁决」400，choice 经注册表回退校验合法并按动作语义执行

#### Scenario: 新上升件自动携带快照
- **WHEN** 某验证管线连续 2 轮同签名失败触发 `maybe_emit_verify_repeat_failure` 写入告警记录
- **THEN** 记录含非空 `choices` 数组，内容与注册表 `verify_repeat_failure` 桶一致

#### Scenario: 一致性自检通过
- **WHEN** import `core.dashboard.data.adjudication_choices`
- **THEN** 模块加载期一致性自检无冲突（新桶复用常量天然五元组一致），注册表正常冻结为 MappingProxyType

### Requirement: scenario_defect_reroute_exhausted 裁决桶

`ADJUDICATION_CHOICES` MUST 新增 `signal_type=scenario_defect_reroute_exhausted` 桶，选项集与发射点 `recommended_action` 文案已列人工出口一一对应（`core/pm_engine/verification/escalation.py` 两发射点 :2103/:3325）：

| id | 语义 | 约定 |
|---|---|---|
| `revise_scenario_reverify` | 修订场景后重验（场景修复 / 场景集过时重出题） | 按引用复用 `_REVISE_SCENARIO_REVERIFY`（requires_payload=True 载荷门原样生效） |
| `continue_auto_fix` | 确认真产品缺陷，打回 implementer 续做 | 按引用复用既有单源常量（reversible-experiment / spec_scoped=True） |
| `manual_fixed_reverify` | 人工处置完成后重置验证重跑 | 按引用复用既有单源常量 |
| `abandon` | 撤销丢弃该 spec | 按引用复用 `_ABANDON`（terminal；人类专属） |

两发射点（改道预算耗尽升级、场景原地修复预算再次耗尽）均经 `pipeline._context.escalation_notifier` 单点，登记后新上升件 MUST 自动携带快照，发射点代码 MUST NOT 需要改动。链上 Administrator 白名单面 MUST 见 `revise_scenario_reverify` / `continue_auto_fix` / `manual_fixed_reverify`（均不在排除集），`abandon` 保持人类专属。

#### Scenario: requires_payload 载荷门生效
- **WHEN** 对存量 `scenario_defect_reroute_exhausted` 告警提交 `choice_id=revise_scenario_reverify` 且不携带必需 JSON 载荷
- **THEN** 执行被载荷门拦截并说明缺载荷，告警保持未处理

#### Scenario: 链上 Admin 拍板面获得新选项
- **WHEN** 链终点上升件（endpoint_kind=arbiter-dead-man）进入链上 Administrator 处置
- **THEN** 其裁决包选项含 `continue_auto_fix`（打回 implementer 修真产品缺陷），不含有 `abandon`

### Requirement: 渲染读侧注册表回退（双通道补全）

「快照与实时解析双通道」语义 MUST 补全到渲染读侧：`core/dashboard/data/admin_alerts.py` 的 `alerts_overview`（告警记录页签数据面）与 `chain_overview`（处置链观测数据面）在视图派生时，对记录 dict 的 `choices` 键**缺失或为 None** 且 `choices_for(signal_type)` 非空的，注入注册表选项集副本。约束：

- **显式 `[]` MUST NOT 回退**（对齐 alert-resolve 先例 code-review item 9c88822928cb：发射点注册表为空快照=本意不可裁决，后注册不追溯放行）。
- 注入 MUST 为视图级（派生拷贝），MUST NOT 写回 `admin_alerts.json` 存储记录。
- 记录已含列表值 `choices` 时 MUST 以记录为准（发射点快照优先），不注入。
- `alerts_overview` 注入 MUST 应用于未处理视图（告警记录页签 Select 渲染消费）；已解决视图不消费选项，不要求注入。`chain_overview` 注入 MUST 应用于 escalations（queue 由其派生，人工队列过滤随之可见）。
- handled 过滤、全局信号守卫、auto_exec 投影等既有管线语义 MUST 不受影响。

#### Scenario: 存量无 choices 告警在告警记录页签浮现选项
- **WHEN** `/api/alerts` 返回一条 choices 键缺失且信号已注册的未处理告警
- **THEN** 该告警条目含注册表选项集，前端渲染裁决下拉（不再是仅「知道了」形态）

#### Scenario: 存量无 choices 链终点件进入人工队列
- **WHEN** `/api/chain` 的 queue 含一条 choices 键缺失且信号已注册的未收口链上升件
- **THEN** 该条目 choices 非空，前端人工队列过滤将其收录并渲染内嵌裁决面板

#### Scenario: 显式空快照仍不可裁决
- **WHEN** 存量记录 `choices=[]`（显式空数组）且其 signal_type 事后被注册
- **THEN** 渲染读侧不注入选项（无下拉），alert-resolve 保持「无合法 choice 集」400 拒绝

#### Scenario: 快照优先于注册表
- **WHEN** 记录携带 choices 快照且其内容与注册表当前定义不一致（发射后注册表曾变更）
- **THEN** 渲染读侧按记录快照呈现，不注入不覆盖

#### Scenario: 存储不被写回
- **WHEN** 两次连续调用 `alerts_overview` / `chain_overview`
- **THEN** `admin_alerts.json` 原始记录的 choices 键状态不变（注入仅存在于返回视图）
