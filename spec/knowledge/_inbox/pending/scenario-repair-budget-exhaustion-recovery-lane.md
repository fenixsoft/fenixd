# judge 场景原地修复预算耗尽的恢复语义（2026-12-04 add-integration-verify 实测）

## 现象
P5 SPEC 在 testing 深水区，judge 连续 3 轮把 fail 归因 test-defect 并原地修复场景文件，第 3 轮后 `_scenario_repair_exhausted_rounds=1`，pipeline 拒收一切 scenario-repaired 申报，SPEC 停泊排程重验。

## 恢复通道（按优先级）
1. **什么都不做（推荐首选）**：首耗自动排程 1800s 后重验（`fix-recovery-path-blockers D3`）。关键事实：**修复成果已持久写进场景文件**，重验阶段1 场景冻结复用修复后的场景集，全绿即走「全绿快道」跳过 judge 机械 verified。实测从最后 fail 到 verified 落地 ~33 分钟，零人工介入。
2. **人工解冻**：`StateMachine.unfreeze_spec(spec, status=None)` 原子清零 exhausted/claims/rerun/reverify 退避全套计数（judge_gate 注释明言「人工解冻后重跑额度恢复」）。dashboard 端点有 `is_spec_frozen` 前置 no-op，非冻结态必须直调 SM。留给「等排程大概率二次耗尽冻结」时提前续预算的场景。
3. 二次耗尽 → frozen → 人工裁决（fenix-approve）。

## 踩坑记录
- 改 `_SCENARIO_REPAIR_MAX_ROUNDS`（state_machine.py:924）无效：拒收门看 STATE 持久计数不看常量。
- daemon 重启救不了即时派发：event_bus 扫描循环 sleep 取入睡时旧值；且重启前若未解冻，启动初扫按未到期 `_dispatch_backoff_until` 跳过。
- 守望终态判定勿用 report.json mtime（执行阶段也写它），用 judge_attribution.json mtime / status 离开 testing / exhausted>0。
- 「只剩 1 个 fail 且证据里写明修法」的 test-defect，排程重验全绿概率高——修复轮的产出在耗尽判定时已经落盘。
