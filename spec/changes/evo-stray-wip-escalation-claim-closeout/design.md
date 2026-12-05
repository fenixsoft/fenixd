# 设计：散件升级告警认领后同步降级收口

## 复查输入（已现成）

_claim_reconcile_locked（core/worktree_manager/stray_wip.py:931）已以只读 git log 计算「指纹文件集全部被基线后提交覆盖且集合 clean」判定，并在核销 signal 条目时持有佐证 commit SHA。本设计不新增判定逻辑，只扩其候选收集与写回面。

## 写回路径

- 候选收集：_claim_reconcile_locked 从 kind==SIGNAL 扩至「同 signal_type、handled=False 的 escalation 条目」，指纹文件集复用其关联 signal 条目的集合；disposition 留痕条目仍排除。
- 写回函数：core/admin_store.py 旁置 escalation 族写回（形态参照 auto_resolve_claim:1829 与 close_escalations_for_run:1473），对命中条目写：
  - severity 降为 info（告警条目 severity 为纯字符串，机械改写可行）；
  - close_cause 署名（先例 6aec6b094174）+「标的物已消解」注记含佐证 commit hash；
  - handled 保持 False——升级条目可能承载需人工知晓的 critical 历史，降级注记后由人工确认收口，框架不代决。

## 边界

- 关联与基线（判定跟随语义，防永不命中缝隙）：escalation 条目**不独立判定**——本轮复查中某 signal 条目判命中（将被核销）时，同 signal_type 且 handled=False 的 escalation 条目直接跟随降级（本族 SPEC_LESS，spec=None 同域）。指纹文件集与 created 基线均取自该 signal 条目，MUST NOT 按 escalation 自身 created 重判覆盖——升级发射晚于认领提交时（signal 挂起期间用户先提交、宽限期后才升级出条），覆盖提交早于 escalation 基线，重判将永不命中。同域多条 signal 部分命中时仅跟随已命中条目，未命中 signal 名下 escalation 保留原状。
- 节流位副作用（设计语义内，非缺陷）：降级注记条目 handled=False 仍占 unhandled_for 去重位（admin_monitor._throttled），同族后续升级发射在其被人工确认 handled=True 前受压制——属「已解待确认」语义的自然延伸，人工确认即释放。
- 数据模型零变更：仍为扁平 JSON 条目，不引入状态枚举。
- 兜底链不动：close_escalations_for_run 与 alert_lifecycle 自愈表维持现状；本件只在认领复查命中这一条路径上生效，其余悬挂形态（如生效核查未通过的 critical）仍走人工。
- 幂等：复查每轮重跑，重复命中时注记覆盖自身结果无副作用。