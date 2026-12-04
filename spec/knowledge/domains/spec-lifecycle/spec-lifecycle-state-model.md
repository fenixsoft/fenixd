<!-- knowledge: capability=spec-lifecycle-state-model rev=4 origin=prehistoric sources=git:44e1443ba-..2026-09-02;spec/changes/add-integration-verify -->

# SPEC 生命周期状态模型

SPEC 生命周期由 `core/state_machine.py` 的有限状态机管理，`STATE.md` 是唯一事实源。

## 现行规则

- 主链状态：`drafted → [reviewing →] ready → implementing → implemented → testing → verified → [integrating →] done → pushed`。
- 打回分支：`testing → bug-found → implementing`，缺陷原地回到实现车道重做。
- `integrating`（add-integration-verify D1）：集成验证阶段，仅 `.spec.yaml` 声明 `integration_verify: true`（严格布尔，非法值提升预检拦截）的 SPEC 机械验证通过后进入——`VERIFIED→INTEGRATING` 是门禁自动路径（GATE_TRANSITIONS 逃生门，人工路径不可达）；`INTEGRATING: [done, bug-found]` 在 VALID_TRANSITIONS。轮次是独立台账实体（`.fenix/iv/<spec>/<n>.json`），不写入 STATE.md：轮 passed 放行既有 done 判定（与 verified→done 共用同一结算尾段）；轮 failed 迁移 bug-found 衔接修复车道（修复闭环重验后自动发起新一轮）；轮 stopped 不迁移状态（终止非失败判词），SPEC 停留 integrating、done 持续阻塞，经弹窗重新发起（重发轮仍 gate）。done SPEC 的追加/重发轮一律非 gate，不触碰状态。车道单例缺席（未部署集成验证）时声明 SPEC 保持既有 verified→done 行为零变化。
- 合法转移集合 `VALID_TRANSITIONS` 约束人工路径；`GATE_TRANSITIONS` 是门禁自动路径额外放行的逃生门白名单，人工调用 `transition` 不得绕过 `VALID_TRANSITIONS`。
- 伴随字段与状态并列存储，不单独立状态：
  - `blocked`：守卫拦截、环境阻塞或冻结期间的状态修饰；
  - `frozen` + `frozen_until` + `_frozen_hold`：冻结终止后现场保全，解冻时清除并置 `_recovery_resume` 续做；冻结期间 `frozen` 字段挡住一切派发；
  - `start_after`：定时拾取锚点，未到期不进入调度。
- 终态集合为 `done` 与 `pushed`；`error`、优先级等元数据随 entry 一并存储。
- `STATE.md` 读写以 `fcntl` 文件锁串行化，写入为原子替换：并发读者任一时刻读到的 entry 要么完整旧值要么完整新值。
- `update_spec` 以落盘完成为返回前提，调用方可依赖「返回即已持久化」语义。
- 冻结现场字段保全：冻结 entry 的 error 字段随冻结现场一并保全，解冻前不得被任何写路径置空。已知开放缺口：daemon 重启后存在冻结 entry 的 error 被清空的观测（frozen 保持 True、error 变 null），写入方疑似 dashboard admin 侧以无 logger 的 StateMachine 实例直写，尚未定位修复——凡依赖冻结 error 做判读，先核对字段实际在位。
- 人工解冻纪律：`unfreeze_spec` MUST 显式传 `status=<原状态>`——缺省兜底 ready 是陷阱（reviewing 等原状态会被压平）；官方通道经 `parse_orig_status` 从冻结 error 文案解析原状态回传。半死态直修：结构化冻结的 error 被 cancel 等路径清掉后残留 `frozen: True` 时，`is_spec_frozen` 失效、API unfreeze no-op——须以 `StateMachine.unfreeze_spec(spec, status=<原状态>)` 直修；先删除引发冻结的问题文件再解冻（解冻后拾取仅约 1 秒，不留修复窗口）。

## 溯源

- 2026-09-02 史前复原（git:44e1443ba-..2026-09-02） — 迁移期已存在的基础规则
- 2026-11-04 memory-distill-open-gaps-hazards（spec/knowledge/_inbox/done/memory-distill-open-gaps-hazards.md） — 折叠冻结现场字段保全规则与其已知开放缺口（daemon 重启后冻结 error 被清空、写入方疑似 NullLogger StateMachine 直写、未定位修复）
- 2026-11-04 memory-distill-ops-runbook（spec/knowledge/_inbox/done/memory-distill-ops-runbook.md） — 折叠人工解冻纪律：unfreeze 显式传 status（缺省 ready 兜底陷阱）、frozen 残留半死态以 unfreeze_spec(status=原状态) 直修、先删问题文件再解冻
- 2026-12-04 add-integration-verify（spec/changes/add-integration-verify/） — 新增 integrating 状态与 gate 轮语义：VERIFIED→INTEGRATING 门禁自动路径、INTEGRATING:[done,bug-found]、轮次独立台账不写 STATE.md、done 追加/重发轮非 gate、车道缺席零差异
