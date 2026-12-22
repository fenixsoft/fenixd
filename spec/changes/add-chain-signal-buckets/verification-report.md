# 验证报告：add-chain-signal-buckets

> ⚠️ 本报告由框架于 2026-12-03T16:39:47Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-03T16:39:40.037203+00:00+run-result@mtime1796315984543226714

## 结论：✅ 通过（verified）

**状态：verified — 8/8 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 8/8 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 8 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 14.77M |
| 本链增量 Token（输出） | 0.15M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| csb-buckets-pytest-green | 读侧回退与新桶回归测试套件全绿：pytest tests/test_chain_signal_buckets.py（8 用例——①无快照存量件经 alerts_overview 注入且 /api/alerts 聚合形状不变形 ②链终点存量件进 queue 且 choices 非空 ③显式 [] 两视图均不注入且 alert-resolve 保持 400 ④快照优先不覆盖 ⑤注入不落盘逐字节一致 ⑥alert-resolve 对存量 verify_repeat_failure 提交 manual_fixed_reverify 不再 400 + auto-exec 对无快照件零自动执行）。断言文案来自实跑（合并 76 passed / 本文件单跑 8 passed）。出处：tasks 2.2/3.1；core/dashboard/data/admin_alerts.py:107（_with_registry_choices） | pass | 0/3 | - |
| csb-choices-baseline-pytest-green | 注册表基线测试套件全绿：pytest tests/test_adjudication_choices.py（68 用例——17 桶基线 test_covers_exactly_17_signal_types、两新桶 id 集精确与载荷门 test_verify_repeat_failure_choice_ids_exact / test_scenario_defect_choice_ids_exact_and_payload_gate、链上 Admin 白名单面 test_admin_chain_allowlist_faces、MappingProxyType 冻结）。断言文案来自实跑（本文件单跑 68 passed）。出处：tasks 1.2；core/dashboard/data/adjudication_choices.py:331/:356（两新桶） | pass | 0/6 | - |
| csb-registry-probe-independent | 跨进程独立探针复核注册表层契约（不依赖实现者测试文件自身正确性）：两新桶选项 id 集精确、revise_scenario_reverify requires_payload=True 载荷门、六选项 risk_tier 分档（ignore/manual_fixed_reverify/continue_auto_fix/revise_scenario_reverify=reversible-experiment、force_advance=state-advance、abandon=terminal）、人类专属排除集成员判定、链上白名单面（滤除排除集后 verify_repeat_failure 仅剩 ignore/manual_fixed_reverify、scenario 桶仅剩三非排除项）、注册表与选项 MappingProxyType 冻结、resolve_choice 桶内命中（action=reset_verification）、未注册信号空集。全部 assert 后打印 PROBE-OK，任一失败进程非零退出。出处：spec delta「verify_repeat_failure 裁决桶」「scenario_defect_reroute_exhausted 裁决桶」；core/dashboard/data/adjudication_choices.py:577（MappingProxyType 冻结） | pass | 0/2 | - |
| csb-knowledge-pages-updated | 知识页口径分离语义已落盘（tasks 4.1/4.2，零 UI 改动的知识治理项）：ops-alert-badge.md 含「badge 与页面待办口径分离」段与两桶登记实例（badge 2→4、队列 0→2 属修复本体）；chain-observability.md 人工队列口径段含回链（ops-alert-badge）与读侧注入注记（_with_registry_choices）。出处：design D6；spec/knowledge/domains/admin-ops/ops-alert-badge.md:15、chain-observability.md:19 | pass | 0/4 | - |
| csb-api-alerts-inject-legacy | GET /api/alerts 跨项目聚合端到端：choices 键缺失的两链终点存量件——Fenix Harness 104d1200115c（verify_repeat_failure，spec=expand-help-docs-coverage-ux）与 dsh-plugins e3d217294903（scenario_defect_reroute_exhausted）——经 alerts_overview 未处理视图读侧注册表回退注入后条目携带注册表选项；注入锚用两桶 desc 的 bucket 内联独有子串（「人工已在链外接管」=verify_repeat_failure 桶 ignore desc、「打回 implementer 续做」=scenario 桶 continue_auto_fix desc，经旧代码实例反证不在响应中出现——出现即注入生效）；聚合形状键 total_unhandled/projects 在场（不变形）。实例数据面=.fenix 链入主树运行态（verify.yaml prepare），实测两件在场。出处：spec delta「渲染读侧注册表回退」Scenario「存量无 choices 告警在告警记录页签浮现选项」；core/dashboard/routes/alert_routes.py:162（alerts_overview 单读聚合）；admin_alerts.py:366（注入窗口） | pass | 0/7 | - |
| csb-api-chain-queue-inject-legacy | GET /api/chain 跨项目聚合端到端：人工队列（queue=escalations 中未收口子集）含两条 choices 键缺失的存量链终点件（104d1200115c + e3d217294903，实测 queue=2），读侧注册表回退（escalations 派生后、auto_exec 投影后、queue 推导前精确窗口注入）使两件 choices 非空——前端人工队列过滤（choices 非空）随之收录，badge 与页面待办错位的根因闭环；注入锚同 alerts 场景（desc bucket 内联独有子串，反证见该场景）。出处：spec delta「渲染读侧注册表回退」Scenario「存量无 choices 链终点件进入人工队列」；core/dashboard/data/admin_alerts.py:532（chain_overview 注入窗口）；tasks 5.2 同款断言语义 | pass | 0/7 | - |
| csb-web-chain-queue-adjudicate | 处置链页签端到端（桌面缺省视口）：运维页默认落处置链页签，人工队列区（队列=链上升件 choices 非空子集）收录两条读侧回退注入后的存量链终点件——行卡信号中文名「验证反复失败」（verify_repeat_failure）与「场景缺陷改道额度耗尽」（scenario_defect_reroute_exhausted）在场，内嵌裁决面板（Select placeholder「选择裁决项」）渲染；展开 queue 首行裁决下拉（data-proto-id='chain-queue-adjudication' 精确定位第一行面板），下拉可见两桶共有选项 label「人工已修复·重置验证重跑」与「撤销丢弃」（bucket 无关锚，queue 首行无论归属哪桶皆成立）。选择器实证：antd v6（package.json antd ^6.6.0）rc-select SelectTrigger.js:70 dropdownPrefixCls=prefixCls+'-dropdown'→.ant-select-dropdown portal 容器、.ant-select-selector 触发区类名体系确认；EscRow 根类名 ov-esc-row（ChainPanel.tsx:302）；queue 首行面板 data-proto-id（ChainPanel.tsx:635，queue[0]=104d1200115c created 最新）。出处：spec delta「存量无 choices 链终点件进入人工队列」；chain-observability.md:19（队列口径与内嵌裁决面板）；URL 路由：hash 路由（config.ts:97 history hash）+ activities 页三页签 ?tab= 预选（activities/index.tsx:303-307），SPA 页 /activities 注册于 app.tsx:356 | pass | 0/8 | - |
| csb-web-alerts-tab-options | 告警记录页签端到端（移动端 390×844 视口——桌面行形态无裁决闭环，逐条人工裁决仅移动端行形态MobileAlertRow 渲染，activities/index.tsx:798 注释「桌面裁决闭环曾有意收敛在概览横幅…移动端行内形态保留不变」，故本场景必须按移动视口出题）：两条 choices 键缺失存量件在未处理列表在场（行描述文本锚——104d1200115c「连续 3 轮同失败签名」、e3d217294903「验证失败清单全部为场景缺陷」），且未处理行内裁决下拉（placeholder「选择处置动作」）渲染在场——choices 非空才渲染 Select（注入后 104/e3d 行即时获得裁决面）。注：placeholder 锚存在 token_budget 快照件假阴性放大（快照件同样渲染该 placeholder），注入语义的精确证据由 api 场景 desc 锚与 cli pytest 承载，本场景承担「行可见+裁决交互面渲染」端到端面。出处：spec delta「存量无 choices 告警在告警记录页签浮现选项」；activities/index.tsx:346-354（MobileAlertRow 裁决 Select）；locales/zh-CN.ts ops.alerts.choicePlaceholder=选择处置动作 | pass | 0/4 | - |

## 本轮场景集变更

场景集与持久化集一致，无变更。

