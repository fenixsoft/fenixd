# Proposal: add-freeze-inflight-repair-mutex

## Why

升级闸门（verify 连续 3 轮失败升级冻结）冻结落地前不检查该 spec 是否有在飞修复 run，落地即击杀在飞修复，已跨日实锤两次：

- 2026-12-03 expand-help-docs-coverage-ux：code-fix-fastlane 04:58:25Z 受理修复并派发；bug-found 打回链 impl run（impl-…-1796274806-a1）05:13:26Z 启动在飞；05:26:59.654Z 升级闸门第 3 轮冻结机械落地（fenix-harness.log:861），05:26:59.988Z 终止在飞 impl run（fenix-harness.log:873；run 归档 frozen-terminated、run_metrics killed_without_cli_result(source=frozen)）。损失：impl 预算 used 3/6 事后人工重置清零（fenix-harness.log:1635 _budget_manual_reset_baseline:3, used:0）、同 spec fastlane 修复 run $13.76 未落地、恢复经 3 个 arbiter run + 人工解冻 + 整轮重派。
- 2026-10-29 fenix-prototype：08:54:44 impl 派发 → 08:55:49 升级闸门冻结 → 同秒终止在飞 impl run（66 秒/7 turns，fenix-harness.log.3）——同根因跨日第二例。

根因（已回源核实）：冻结分支（core/pm_engine/family.py:1440-1520）落地前仅做 _prewrite_guard 三查（脏值/已冻结/状态漂移，family.py:465-530），无任何「在飞 impl/code-fix 修复 run」检查；冻结落地即经 frozen-terminated 终态链路击杀在飞子进程（写侧权威终态常量 `RUN_TERMINAL_EVENT_TYPES` 含 frozen-terminated，core/agent_runner/liveness.py:184-192；空壳击杀判定 core/pm_engine/escalation_chain.py:1640-1676；机制源出已归档 SPEC spec/archive/2026-09-25-add-freeze-stop-inflight-agents）。

## What Changes

- **冻结前在飞修复检查**：升级闸门冻结分支（_prewrite_guard 三查之后、写 frozen 之前）新增检查——按 spec 查 impl 车道（bug-found 打回链 impl run）与 code-fix 车道（fastlane run）双车道在飞状态（活子进程树/worktree 活跃判定，不使用不可信的 active_runs 计数）；任一在飞则本扫描周期不落地冻结，顺延一个周期重判并留痕「升级冻结顺延」。
- **顺延上限**：连续顺延 ≥2 个扫描周期后照常落地冻结（error 注明「在飞修复等待超限」），防在飞 run 异常长挂导致闸门永不落地；在飞 run 到达终态（失败/超时/成功）后下一周期照常判定。

## Capabilities

### escalation-freeze-inflight-check

见 specs/escalation-freeze-inflight-check/spec.md。

## Impact

- core/pm_engine/family.py 升级闸门冻结分支新增在飞检查与顺延分支。
- tests/test_freeze_inflight_repair_mutex.py 新增行为测试。
- 不改变冻结判据（fail_rounds≥3）与冻结后处置（停在飞、wip checkpoint 进度保全）；不改变 fastlane/impl 两车道自身的派发与受理逻辑。
- 与在途 fix-verify-loop-convergence 互补（其治理打回前拒绝重派，本 SPEC 管冻结侧互斥）；与 evo-add-repair-claim-fingerprint-gate 的 _repair_dispatch_fingerprint 登记复用读取、不改其语义。
- 范围外：env 阻塞冻结车道（core/pm_engine/verification/escalation.py，ENV_BLOCK_FREEZE_THRESHOLD 连续 2 轮 env 阻塞即冻结）存在同构的「冻结落地击杀在飞修复」风险，但其触发源为 infra/env 判定而非失败轮数升级，本 SPEC 不覆盖，留待后续独立 SPEC 评估。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/05-verification.md
knowledge_pages:
  - spec/knowledge/domains/code-fix-lane/inplace-bug-repair.md
no_impact: null
```

- docs/help/guides/05-verification.md：「修复循环三轮熔断」与冻结判定机制描述需补在飞检查顺延语义（05-verification.md:127、:170）。
- spec/knowledge/domains/code-fix-lane/inplace-bug-repair.md：「失败轮数升级闸门」条目（inplace-bug-repair.md:16）需补「达阈值且无在飞修复才落地，否则顺延（上限 2 周期）」。