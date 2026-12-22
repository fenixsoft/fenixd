# 立项请求

## 用户原话（2026-12-03 报障）

> 运维菜单显示有两个待办数量（显示在菜单的badge中），但是进入后链待办没有任何数据

## 排查结论确认后的立项选择

根因调查（详见 spec/knowledge/_inbox/pending/ops-badge-chain-queue-choices-registry-gap.md）确认：badge 的 2 条（token_budget，choices 齐全）与处置链人工队列的 2 条（verify_repeat_failure / scenario_defect_reroute_exhausted，链终点上升件但信号未登记裁决桶、choices 为空被队列过滤）是两批不同告警；链终点信号缺桶违背 adjudication-choices-registry 契约（升级面新增 signal_type MUST 同步登记桶）。

向用户给出三条修复路线（热修复 / 正路 SPEC / 暂不处理）后，用户选择：

> 立项 SPEC 正路修复

## 需求决策（ask_user_question 二次确认，用户全部采纳建议项）

1. **范围** = 两信号+读侧补全：登记 verify_repeat_failure 与 scenario_defect_reroute_exhausted 两个链终点信号的裁决桶；补全读侧「快照缺失回退注册表」双通道（目前仅 alert-resolve 执行面有回退，alerts_overview / chain_overview 渲染序列化与前端均只读快照——只登记桶存量滞留件仍不浮现）；连带最小口径治理。其余未注册升级信号的桶审计另立或留 inbox。
2. **口径治理** = 最小治理：badge 口径不变（计全部裁决件），仅在知识页记录 badge 与链队列的口径分离语义，零 UI 改动。
3. **执行模式** = full。
4. **时机** = 立即执行（注册后 daemon 立即拾取）。

## 验收意图

登记桶 + 读侧回退后：两条存量滞留件（Fenix Harness 项目的 verify_repeat_failure、dsh-plugins 项目的 scenario_defect_reroute_exhausted）在处置链人工队列与告警记录页签即时浮现且可裁决（alert-resolve 不再 400），无需重发告警；新上升件经 family.py 快照单点自动携带选项。
