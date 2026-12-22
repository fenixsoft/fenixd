# 散件升级告警认领后同步降级收口

## 背景

maintree_stray_wip_stale（主树散件 WIP 滞留盘点信号）的处置链中，用户自行提交收编后，认领复查（claim-reconcile，core/worktree_manager/stray_wip.py:931 _claim_reconcile_locked）会自动核销 kind=SIGNAL 条目——11-30 15:43 用户提交 34a8652 后 12 秒，signal 条目 5795648c7fef 即被自动核销（fenix-harness.log:23708）。但同族升级（escalation）条目被写回白名单结构性排除：core/admin_store.py:1829 auto_resolve_claim 过滤 kind!=SIGNAL 即跳过，兜底 close_escalations_for_run（admin_store.py:1473）仅认处置 run 落 resolved/partially-resolved/escalated 终态，alert_lifecycle.py 三张自愈表也不含该族——升级条目因此永无自动收口出口。

已发生损失：同型悬挂已两轮兑现（11-24 轮 signal 30 条当轮核销而升级条目迟至次日；11-30 轮两条升级告警 6485c9e817ca major / 7e329471e320 critical 悬挂 37.7 小时跨日至今），同族 26 条 handled=False 积压；早前同族悬挂曾烧 3 个 admin run ≈$4.25。

## 目标

认领复查通过（指纹文件集全部被基线后提交覆盖且工作区 clean）时，将同 signal_type 且 handled=False 的 escalation 条目一并降级注记：severity 降为 info、附「标的物已消解」注记与佐证 commit hash，handled 保持 False 待人工确认（已解待确认语义）。

## 非目标

- 不改变 disposition 留痕条目不可经认领路径写回的既有文档化设计（admin_store.py auto_resolve_claim docstring）。
- 不改告警数据模型结构（保持扁平 JSON、handled 布尔）。
- 不动 alert_lifecycle.py 自愈表（本件走认领复查路径，不新增自愈信号类型）。