# Design — 登记链终点信号裁决桶并补读侧回退

## D1 桶选型：复用既有单源常量，不新增执行器动词

verify_repeat_failure 的实弹证据（Fenix Harness 链 chain-1796275619558-f757c7c0 endpoint_reason）给出的唯一收敛动作是「人工合回已验证修复分支到 main」——红线 3 禁 Agent 手工 merge 产品分支，故**否决**「新增 merge_and_unfreeze 执行器动词」路线：新动词要扩执行器面、越权边界与留痕契约，而 `manual_fixed_reverify`（人工已修复，重置验证重跑）已语义覆盖「人工在链外完成合回 → 解冻重验」的完整出口，人类操作在系统外、系统只接「已修复」事实。`ignore` 给「确认保持冻结不动作」的知情出口，`force_advance`/`abandon` 分别给「跳过重验收尾」与「放弃」的降级出口（均人类专属排除集内，链上 Admin 不可达）。

scenario_defect_reroute_exhausted 的选项集直接对齐两发射点 `recommended_action` 文案已列的出口 ①②③④（修订场景重验 / 真缺陷打回实现 / 人工处置后重验 / 放弃），全部复用既有常量——文案与注册表从此互为印证，不再各说各话。

登记桶后发射点零改动：`core/pm_engine/family.py` `_send_human_escalation_alert` :2468-2472 与 `_fallback_write_escalation` 的快照单点自动取到新桶；链上 Admin 白名单面（注册表滤除 `ADMIN_CHAIN_EXCLUDED_CHOICE_IDS` 七项）自动收敛为非排除集子集。

## D2 auto-exec 交互：无需策略改动，用测试钉死隔离边界

风险假设：新桶的 reversible 档选项（manual_fixed_reverify / continue_auto_fix / revise_scenario_reverify）会被策略引擎对存量滞留件自动执行（解冻重验必败 → 再冻结 → 空转循环）。

**实读否决该假设**：`core/admin_auto_exec.py` 策略引擎全部读路径直连 `AdminStore.read_all()`（:367/:593/:665/:798/:819——原始存储记录），不经 `alerts_overview`/`chain_overview` 视图；判据①「推荐明确」的候选集取**告警记录的 `choices[]` 快照**（:27-31、`extract_recommended_choice` :166），存量滞留件无快照 → 候选集空 → 判据不过 → 「宁跳过勿误执行」。读侧注入（R3）只存在于返回视图，永远到不了引擎。

新上升件带快照后，若 arbiter 调查推荐正向提及某 reversible 选项，grace 满后自动执行——这正是 add-adjudication-auto-exec 的设计语义（压缩「机器已有答案、等人点击」空转），非回归。

落一条回归测试钉死边界：对无 choices 快照的存量 `verify_repeat_failure` 记录，注册桶后 `scan_once`/投影 MUST NOT 产生自动执行（判据①候选空）。

## D3 读侧注入点：数据层单点助手，两视图各一处调用

候选位对比：

- **数据层单点助手（选定）**：`core/dashboard/data/admin_alerts.py` 新增 `_with_registry_choices(records)`（命名随实现），`alerts_overview` 在未处理视图派生前、`chain_overview` 在 escalations 列表派生后、auto_exec 投影后、queue 推导前的精确窗口各调用一次。chain_overview 窗口 MUST NOT 再提前：escalations 元素为 `dict(rec)` 拷贝、queue 为其同对象子集自然继承（注入不提前也可见），而 auto_exec 投影经 `extract_recommended_choice`（core/admin_auto_exec.py:227，判据①候选集取记录 `choices[]` 快照）读同一记录——提前注入会让存量滞留件的 auto_exec 推荐徽标从 None 误变为有推荐，策略引擎却读原始存储不执行，观测徽标与实际策略脱节（与 tasks 2.1「投影不受影响」注记同口径）。覆盖面天然完整：`/api/alerts` 聚合与单项目读路径都经 `alerts_overview` 或同源记录派生，`/api/chain` 经 `chain_overview`。
- 前端回退（否决）：注册表在后端，前端无从取表；且需改 Select 渲染、队列过滤两处，点多易漏。
- API 路由层注入（否决）：`_api_alerts`/`_api_chain` 各自重复注入，漏掉未来新增消费路由。

存储安全依据：`AdminStore.read_all`（core/admin_store.py:1197，docstring 明示「每次调用重新解析文件，返回独立列表，与内部状态无共享引用」）——注入施加在独立解析对象上无落盘风险；助手仍在注入时对被改记录做 `dict(rec)` 防御拷贝，防未来 read_all 改共享缓存时视图污染存储。

注入语义（与 spec 一致）：键缺失或 None 且 `choices_for(signal_type)` 非空 → 注入注册表选项副本；显式 `[]` 不动；记录已有列表值不动（快照优先）。signal_type 缺失/空串按未注册处理（choices_for 空集，天然跳过）。

## D4 显式 `[]` 语义：对齐 alert-resolve 先例

显式空快照 = 发射时刻注册表为空、本意不可裁决；事后登记不追溯放行（否则绕过 code-review item 14b854aeccf9 堵住的破坏性动词直通口子）。键缺失/None = 存量先于注册的历史件，回退实时表——「缺失」与「显式空」必须 `isinstance(ch, list)` 区分，不能 `or` 判空混同（同 alert_routes.py:676 的判别式）。

## D5 快照优先：发射时刻裁决空间不漂移

记录已有 choices 快照时以快照为准（不注入不覆盖）：快照是发射时刻的裁决空间声明，注册表事后演进（改 desc、增删选项）不追溯已发射件；alert-resolve 执行面同口径（记录优先、缺失回退），渲染面与执行面从此一致。

## D6 badge 口径分离：零 UI 改动，知识页记录

读侧回退生效后 badge 自然收敛：badge=全部 choices 非空未处理告警（本单后含两条存量滞留件，2→4 属正确计数），链队列=链上升件子集（0→2，即本次修复本身），告警记录页签=全量未处理。三面数字不同**各有含义**而非缺陷。在 `spec/knowledge/domains/admin-ops/ops-alert-badge.md` 增补口径分离段（badge/链队列/告警页签三面口径对照与「何时数字不同属正常」判定），`chain-observability.md` 人工队列段回链。不新增 i18n 键：桶选项 label/desc 为注册表内联中文（token_budget 先例），前端按记录 choices 原样渲染。

## 风险与对策

| 风险 | 对策 |
|---|---|
| import 期一致性自检对新增桶 fail-fast | 全部按引用复用单源常量，`ignore` 复用 token_budget 同款五元组形态；测试断言 import 成功 + 冻结 MappingProxyType |
| 队列/badge 数字跳变（0→2、2→4）被误报回归 | 属修复本体；知识页口径分离段说明；验证场景按「存量滞留件浮现」正向断言 |
| auto-exec 误执行存量件 | D2 隔离边界 + 回归测试钉死 |
| 读侧注入面扩大到横幅等未预见消费方 | 横幅（AlertBanner）本就按 choices 渲染裁决交互，滞留件浮现属预期；测试覆盖 /api/alerts 聚合形状不变形（projects/total_unhandled 等既有字段不变） |
