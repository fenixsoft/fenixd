# 缺陷修复
> 最后更新：2026-12-19 01:11 UTC+8

缺陷修复。本域承载审查发现到修复合回的编排、agent 契约与配套治理，含修复写入卫生（agent 侧三条写入纪律 + 批收尾机械度量留痕不阻断）。本域能力页清单如下。

## 能力页

| 能力页 | 简介 | 更新时间 |
| --- | --- | --- |
| [code-fix-lane](code-fix-lane.md) | 自动修复车道编排（两路激活/批循环/波前定向校验门禁〔.test 对应物 esbuild+node、tsc 不承重〕/修复写入卫生核查〔注释行/编号注记行/超限条目三指标留痕不阻断〕/回归契约缺失 fail-closed 与无测试体系四探针豁免结案 + 回归提醒车道 marker 分流〔disabled 免信号仍拦批、waived 视同已满足放行批〕/回归门合回与失败明细映射喂侧归一/回归失败基线对照分诊/滞后映射条目判别与处置/合回冲突定向救回/回归异常熔断与零失败面收口及证据留存/失败批重派预算分档/与审查车道调度解耦） | 2026-12-18 13:37 |
| [code-fix-merge-gate](code-fix-merge-gate.md) | 合并门纯标记提交放行与弃件留证（fixed=0 批形态核查放行 fenix-ignore 标记批/全批 ignored 收尾分支同治/拒合回弃件强制留证完整 SHA 先于清理/产物去向进链 rollup 对账） | 2026-11-16 22:13 |
| [codefix-affinity-batching](codefix-affinity-batching.md) | 选批文件亲和性装箱、波次上限自适应、批收尾回归两段式（中间批定向/末批全量兜底） | 2026-10-06 07:29 |
| [code-review-fix-pacing](code-review-fix-pacing.md) | 审查发现分级修复节奏（severity 门限与周批：总开关缺省旁路/达门限当日批/低于门限挂起整组周批放行/regression- 豁免/双入口同门/链收敛挂起对账） | 2026-10-30 21:01 |
| [codefix-test-targets-sanitization](codefix-test-targets-sanitization.md) | 回归占位符回退消毒（四条回退/重试路径占位符替换缺省 tests/、判别读原件、周期回归通道豁免） | 2026-10-06 07:29 |
| [codefix-digest-cost-metrics](codefix-digest-cost-metrics.md) | 消化链成本度量（run 工具构成指标 tool_uses/text_turns、链级 rollup 覆盖全部 run 不漏样本） | 2026-10-06 07:40 |
| [code-fix-batch-parallel](code-fix-batch-parallel.md) | 批内并行处置（orchestrator 派子代理、单写者落盘、三级兜底、波前定向校验后逐组提交、收尾一次验证不阻塞 commit） | 2026-12-05 10:42 |
| [code-fix-api-timeout-salvage](code-fix-api-timeout-salvage.md) | 批 run API 超时签名判别与失败现场抢救（salvage 提交保全、legacy 复用接续、非超时行为保形） | 2026-10-06 02:53 |
| [code-fix-batch-selfheal](code-fix-batch-selfheal.md) | 修复批失败自愈（现场即弃〔API 超时例外走抢救〕、三态收尾、两层跳过与按回归终局形态分档的重试预算〔含 timeout 零失败面异常形态〕、登记闭环核销与解除核销终点对齐） | 2026-10-30 20:06 |
| [codefix-night-quiet-window](codefix-night-quiet-window.md) | 夜间静默窗投递守卫（多窗列表解析命中任一窗避让、落窗与预计跨窗双形态拦截、窗末自动放行、窗次幂等武装/解除留痕、与冷却取更晚共存、手动触发同受守卫） | 2026-10-30 21:56 |
| [code-fix-wipgate-defer](code-fix-wipgate-defer.md) | 修复批合回 WIP 阻断延迟合回（暂态零预算、现场保留+放锁、自动重试） | 2026-10-03 04:59 |
| [code-fix-agent](code-fix-agent.md) | code-fix 修复 agent（四处注册点/模型链回退/worktree 写权限与产物契约含写入卫生三条〔无新注释与 docstring/禁台账编号注记/每条 ≤30 行需说明〕/定向重试轮契约/LLM 拒绝出口 skip_reason 白名单与跨轮 fixed 优先） | 2026-12-18 13:37 |
| [code-fix-config](code-fix-config.md) | code-fix 车道配置 | 2026-10-04 05:11 |
| [code-fix-progress](code-fix-progress.md) | 修复进度聚合与呈现（快照结构/活口径分母 done+open/可见性验收口径/只读 API/项目页呈现与停轮询终态 visibilitychange 恢复） | 2026-11-04 17:07 |
| [code-fix-item-level-progress](code-fix-item-level-progress.md) | 修复批内条级进度（读侧实时合成与呈现） | 2026-10-03 04:59 |
| [code-fix-manual-trigger](code-fix-manual-trigger.md) | 手工触发修复的 checkpoint 授权 | 2026-10-03 04:59 |
| [code-fix-safe-stop](code-fix-safe-stop.md) | 链安全停车（enabled 拦不住 live 链与定向重试无闸两条失效面/顺序敏感四步停车程序与 fix-progress 终态形态/根因类批量失败的台账处置纪律） | 2026-11-24 16:38 |
| [code-fix-chain-terminal-registration](code-fix-chain-terminal-registration.md) | disabled 终态收口双面登记（admin 告警+todo 待办含三要素、三谓词判重与重触发窗口重置、双通道独立 fail-open、批在飞提示写点与空闲态不登记） | 2026-12-19 01:11 |
| [regression-auto-fix](regression-auto-fix.md) | 回归问题一键自动修复（快照→code-fix 台账转换 + 触发回链） | 2026-10-03 04:59 |
| [correctness](correctness.md) | 代码审查正确性缺陷修复批（CR 台账机械生成） | 2026-09-27 18:05 |
| [robustness](robustness.md) | 代码审查健壮性缺陷修复批（CR 台账机械生成） | 2026-09-27 18:05 |
| [robustness-edge-cases](robustness-edge-cases.md) | 边界场景健壮性修复批 | 2026-10-03 04:59 |
| [deferred-findings-fixes](deferred-findings-fixes.md) | 审查遗留缺陷修复消化 | 2026-10-03 04:59 |
| [minor-defect-fastlane](minor-defect-fastlane.md) | 轻微缺陷快车道（三条件阈值判定、子集重验场景集〔前置链+下游递归〕、执行根含修复分支〔延迟清理+cli 快照基线同切〕、受理重验空转止损不计升级连败、连续两次失败强制回落整轮、审查门不豁免） | 2026-12-05 13:22 |
| [inplace-bug-repair](inplace-bug-repair.md) | 验证发现缺陷的原位修复（bug-found 打回链 tasks.md 注入/失败轮数计数与 3 轮升级冻结闸门/冻结落地前 impl+code-fix 双车道在飞修复互斥顺延〔上限 2 周期〕/derive 派生模式分流） | 2026-12-05 13:19 |
| [bug-repair-mode-config](bug-repair-mode-config.md) | 缺陷修复模式配置 | 2026-10-03 04:59 |
| [repair-commit-enforcement](repair-commit-enforcement.md) | 修复必须落提交的强制门 | 2026-10-03 04:59 |
| [repair-lane-dedup](repair-lane-dedup.md) | 修复车道去重 | 2026-10-03 04:59 |
| [fix-chain-regression-inheritance](fix-chain-regression-inheritance.md) | 修复链回归继承 | 2026-10-03 04:59 |
| [fix-family-convergence-governor](fix-family-convergence-governor.md) | 修复族收敛治理 | 2026-10-03 04:59 |
