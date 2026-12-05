# Design

## 执行根决策扩展

- pipeline.py _execute_stage2 执行根决策（约 :3796-3831）：新增前置判断——本轮受理上下文带修复分支且台账 status=fixed 时，执行根优先指向修复分支构建实例。复用 _contract_static_servers 的 serving-worktree 决策路（pipeline.py:3796-3801）承接，不新建实例体系；code-fix run 本有分支 dev-server 先例（fork 面已在）。
- worktree 清理时序：现状重验前约 47 秒 worktree 已被 cleanup（12-03 实测 05:26:01 cleanup vs 05:26:53 reverify）——主案取「延迟清理」：fastlane 成功后的清理推迟至受理重验终态之后，重验完成后清理照常回收；避免引入独立 serving 重建的额外面。
- cli 快照同步受益：修复分支在场时快照基线改从修复分支切（替代 git worktree add --detach HEAD），消除 cli 子集对分支修复的同类盲区（pipeline.py:426-436 仅 cli 触发隔离但基线仍是 HEAD）。

## 空转止损（防御层）

- 子集重验败时对账：分支存在 + 台账 status=fixed + 修复提交不在执行根可见域（git merge-base --is-ancestor 对账）→ 判「受理重验空转」，不计升级连败、记诊断信号、顺延（PREFLIGHT_DEFERRED 形态，留痕周期重判）。
- 该层为防御性兜底：执行根修正（主案）落地后空转不再发生，止损层防执行根决策回归或修复分支被外部清理的残余形态。

## 方案取舍

- 不取建议①（先合回再重验）：与合回主线纪律（verified 后才合回）时序相逆，未验证修复提前入主树有污染面，需增豁免门改造面大。
- 取②+③组合：②解决「修复永不被受理重验看到」的结构缺口，③兜住②未覆盖的残余形态，两层互补。

## 边界

- 升级闸门连败对账只在「修复不可见」时豁免；修复在执行根可见且仍败，照常计数升级。
- 升级闸门自身与在飞修复 run 的互斥（冻结前重检）由 add-freeze-inflight-repair-mutex 承接，本 SPEC 不重复。