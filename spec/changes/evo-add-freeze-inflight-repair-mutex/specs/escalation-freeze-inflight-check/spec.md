# escalation-freeze-inflight-check

升级闸门（verify 连续失败升级冻结）在落地冻结前，必须确认该 spec 无在飞修复 run：impl 车道（bug-found 打回链 impl run）与 code-fix 车道（fastlane run）双覆盖，任一在飞即顺延。在飞判定以活子进程树与 worktree 活跃状态为准，不以 active_runs 计数为准（该计数不可信）。顺延以扫描周期为单位：在飞则本周期不落地、留痕「升级冻结顺延」；连续顺延超过 2 个扫描周期则照常冻结并在 error 注明等待超限；在飞 run 终态后下一周期恢复照常判定。冻结判据与冻结后处置（停在飞、进度保全）不变。