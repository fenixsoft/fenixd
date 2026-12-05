# escalation-freeze-inflight-check Specification

## ADDED Requirements

### Requirement: 升级冻结前在飞修复互斥检查

升级闸门（verify 连续失败升级冻结，fail_rounds≥3）在落地冻结前，必须确认该 spec 无在飞修复 run：impl 车道（bug-found 打回链 impl run）与 code-fix 车道（fastlane run）双覆盖，任一在飞即顺延落地。在飞判定以活子进程树与 worktree 活跃状态为准，不以 active_runs 计数为准（该计数不可信）。冻结判据（fail_rounds≥3）与冻结后处置（停在飞、进度保全）不变。

#### Scenario: 在飞修复 run 抑制冻结落地

- **WHEN** 升级闸门判定 fail_rounds≥3 且该 spec 存在在飞修复 run（impl 车道或 code-fix 车道任一，按活子进程树/worktree 活跃判定）
- **THEN** 本扫描周期不落地冻结，日志与告警面板留痕「升级冻结顺延」并计 spec 级顺延轮次，在飞子进程不被击杀

#### Scenario: 连续顺延达到上限强制落地

- **WHEN** 连续顺延达到 2 个扫描周期后在飞修复 run 仍未到达终态
- **THEN** 照常落地冻结，error 追加「在飞修复等待超限（顺延 N 轮）」标注

#### Scenario: 在飞 run 终态后恢复照常判定

- **WHEN** 在飞修复 run 到达终态（失败/超时/成功）
- **THEN** 下一扫描周期恢复照常判定：失败/超时则冻结正常落地；成功则验证结果刷新失败面、闸门按新结果自然消解，无需冻结

#### Scenario: 无在飞 run 时行为与现状一致

- **WHEN** 升级闸门判定 fail_rounds≥3 且双车道均无在飞修复 run
- **THEN** 冻结照常落地，行为与现状完全一致
