# ADR-391：集成验证轮次独立台账、gate 判定随 SPEC 当前状态

date: 2026-12-04
status: accepted

## Context

集成验证给 SPEC 生命周期引入「轮」概念：同一 SPEC 可多轮（失败后修复重验、用户重发），done SPEC 还能追加一次性轮。轮信息若写入 STATE.md，状态文件将承载高频进度与逐场景判词明细、字段面膨胀，且追加轮有污染既有 done 结论的风险；若以触发来源（立项声明/done追加/用户重发）判定轮能否放行 done，判定分支会随来源种类蔓延，每加一种触发方式就要改一次 gate 逻辑。

## Decision

轮次是独立台账实体：`.fenix/iv/<spec>/<轮次>.json`（与 `.fenix/runs/` 平级），逐场景进度另写 progress JSONL，均不进 STATE.md；状态机只新增 `integrating` 一个状态（`VALID_TRANSITIONS: [done, bug-found]`，`VERIFIED→INTEGRATING` 走 GATE_TRANSITIONS 门禁自动路径）。轮是否 gate done 由 SPEC 当前状态这一单一判据决定：SPEC 处于 `integrating` 时其活跃轮为 gate 轮（passed 才放行 done），done SPEC 的追加/重发轮一律非 gate——不看触发来源、不迁移状态。

## Consequences

done 结论不可能被追加轮触碰，STATE.md 字段面零增长，轮次台账为纯增量文件、回滚无迁移负担。代价：轮终态→状态机需要事件回调咽喉（车道 `set_terminal_hook` → pm_engine 流转），GUI 观察轮次需要独立 API（不能复用 STATE 读面）；「用户终止后 SPEC 停留 integrating、done 持续阻塞」的语义依赖该 gate 判据而非来源标记，后续新增触发方式时零 gate 逻辑改动。
