# fastlane-reverify-repair-visibility

fastlane 受理重验（子集重验）的执行根必须可能包含已受理修复：本轮存在修复分支且台账 status=fixed 时，纯 web/api 集与 cli 快照的子集重验执行根指向修复分支构建实例（复用既有 serving-worktree 决策路），不再落 main-tree/HEAD 快照；修复 worktree 清理延迟至受理重验终态之后。子集重验失败时先对账修复分支合回状态与执行根可见性：修复提交不在执行根可见域时判「受理重验空转」，不计入升级闸门连败计数、不触发升级冻结，记诊断信号并顺延；修复在执行根可见且仍失败则照常计数升级。合回主线纪律（verified 后才合回）不变。