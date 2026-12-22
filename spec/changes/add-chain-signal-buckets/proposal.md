# Proposal — 登记链终点信号裁决桶并补读侧回退

## 1. 背景与问题

用户报障：运维菜单 badge 显示 2 条待办，进入运维页（缺省落「处置链」页签）后人工队列无数据。

根因（已实锤，证据见 `spec/knowledge/_inbox/pending/ops-badge-chain-queue-choices-registry-gap.md`）：

- badge 的 2 = dsh-plugins 项目两条 `token_budget` 告警（choices 快照齐全，不在链上，仅在「告警记录」页签可见）。
- 链队列的 2 = Fenix Harness 项目 `verify_repeat_failure`（id=104d1200115c）与 dsh-plugins 项目 `scenario_defect_reroute_exhausted`（id=e3d217294903）两条链终点上升件。二者是 2026-09-27 add-human-adjudication-choices 之后的**新增升级信号**，登记时未同步登记裁决桶（`core/dashboard/data/adjudication_choices.py` 的 `ADJUDICATION_CHOICES` 无此二信号的桶），发射点 `core/pm_engine/family.py` `_send_human_escalation_alert`（:2468-2472，`choices_for` 空集不写字段）不发 choices 快照，前端队列过滤（`ChainPanel.tsx:806-807` choices 非空才入队）将其隐藏——**违背 adjudication-choices-registry 契约**：升级信号发射面新增 signal_type 时注册表 MUST 同步登记桶，缺桶是结构性空转（链上白名单空、人工 alert-resolve 空集 400、badge 与页面待办永远错位）。

连带发现的第二层缺陷：契约承诺的「快照缺失回退注册表实时解析」双通道**只在 alert-resolve 执行面实现**（`core/dashboard/routes/alert_routes.py:676`，键缺失/None 回退 `choices_for`、显式 `[]` 不回退）；渲染读侧（`core/dashboard/data/admin_alerts.py` 的 `alerts_overview`/`chain_overview` 序列化、前端 Select 与队列过滤）均只读记录快照——**即使登记桶，存量滞留件在裁决面依旧不可见**。

## 2. 提案（四项变更）

### R1 登记 `verify_repeat_failure` 裁决桶

语义：连续 ≥2 轮同签名验证失败直发 Arbiter 早期调查（`core/pm_engine/verification/escalation.py:1404`），链终点 arbiter-escalated 上升后为人工裁决包。存量实弹证据（Fenix Harness 链 chain-1796275619558-f757c7c0）：3/3 轮同签名，唯一收敛动作=人工合回已验证修复分支（红线 3 禁 Agent 代行），冻结为设计内正确终态。

选项集（复用既有单源常量，跨桶一致性自检钉死五元组）：

- `ignore`（知情确认）：确认保持冻结不动作，仅关告警。
- `manual_fixed_reverify`（人工已修复，重置验证重跑）：人工在链外完成合回后解冻重验——证据支持的**主出口**。
- `force_advance`（推进收尾）：人工拍板跳过重验直接收尾（state-advance，人类专属——在 ADMIN_CHAIN_EXCLUDED 排除集内）。
- `_ABANDON`（撤销丢弃，terminal，人类专属）。

### R2 登记 `scenario_defect_reroute_exhausted` 裁决桶

语义：验证失败清单全为场景缺陷且改道重派预算耗尽，升级人工（`core/pm_engine/verification/escalation.py:2103/:3325` 两发射点均走 `escalation_notifier` 单点）。存量实弹证据（dsh-plugins 链 chain-1796269646008-3e31610c）：7 个失败根因为真产品缺陷，需 implementer 开发介入。发射点 recommended_action 文案已列人工出口 ①场景修复 ②真缺陷打回实现 ③过时重出题 ④人工处置后重验。

选项集（与文案出口一一对应）：

- `revise_scenario_reverify`（修订场景重验，①③；复用 `_REVISE_SCENARIO_REVERIFY`，requires_payload=True 载荷门生效）。
- `continue_auto_fix`（打回 implementer 续做，②）。
- `manual_fixed_reverify`（④人工处置完重验）。
- `_ABANDON`（terminal，人类专属）。

### R3 读侧注册表回退（双通道补全）

`core/dashboard/data/admin_alerts.py` 新增单点助手：记录 dict 的 `choices` 键缺失或为 None 时注入 `choices_for(signal_type)` 非空结果（视图级拷贝、不落盘）；**显式 `[]` 不回退**（对齐 alert-resolve 先例 code-review item 9c88822928cb：发射点注册表为空快照=本意不可裁决，后注册不追溯放行）。应用两处：`alerts_overview`（未处理视图派生前应用、已解决视图不注入——对齐 spec 约束与 tasks 2.1 口径，告警记录页签即时浮现）与 `chain_overview`（escalations 派生后、auto_exec 投影后、queue 推导前的精确窗口，人工队列即时浮现——窗口理由见 design D3）。

### R4 知识页口径分离语义（最小治理）

badge 口径不变（计全部 choices 非空未处理告警，跨页签）。在 `spec/knowledge/domains/admin-ops/` 相应能力页补记口径分离语义：badge=全裁决面计数，链队列=链上升件子集，告警记录页签=全量——三面数字可不同且各有含义，零 UI 改动。

## 3. 生效路径（无数据迁移）

- 新上升件：发射点快照单点自动携带新桶选项，零改动。
- 存量滞留件：读侧回退使其在队列/告警页签即时浮现、alert-resolve 回退注册表即时可裁决（后者已实现）。
- 链上 Admin 白名单面：注册后 `resolve_choice` 全表反查可达，Admin 环境获得非排除集选项（两桶的 admin 面 = ignore/manual_fixed_reverify/revise_scenario_reverify/continue_auto_fix，force_advance/abandon 保持人类专属）。

## 4. 范围外（Out of Scope）

- 其余十余个未注册升级面信号（impl_budget_exempt_loop、verdict_* 族等）的桶登记——另立 SPEC 或留 inbox 治理。
- badge 计数口径改动与任何 UI 改动（用户已确认最小治理）。
- 存量告警记录的数据回填/迁移（读侧回退已覆盖，双通道语义即为此设计）。
- 自动执行策略引擎（core/admin_auto_exec.py）判据改动——design 阶段核实新桶与自动执行的交互（见 design D-风险项），若证实需要策略级防护则**另立 SPEC**，不在本单扩面。

## 5. 影响与风险

- 注册表 import 期一致性自检（五元组跨桶一致）会校验新桶——复用既有单源常量天然通过；新增 `ignore` 复用 token_budget 同款形态（action=ignore/spec_scoped=False/reversible-experiment）。
- `risk_tier` 跨桶一致性钉死：`continue_auto_fix`/`manual_fixed_reverify`/`revise_scenario_reverify` 既有桶均为 reversible-experiment，本单不可按桶改档（改档=破坏一致性不变式）；auto-exec 是否会对新桶自动执行 reversible 档选项（如解冻重验必败循环）由 design 核实判据链后落测试钉死。
- 读侧回退扩大 choices 可见面：已 handled 过滤、显式 `[]` 不可裁决语义、全局信号守卫均不受影响（测试钉死）。
