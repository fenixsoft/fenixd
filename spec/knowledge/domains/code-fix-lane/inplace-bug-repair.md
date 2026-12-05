# 验证缺陷原地修复

<!-- knowledge: capability=inplace-bug-repair rev=4
     sources=spec/archive/2026-09-05-add-inplace-bug-repair,spec/archive/2026-09-12-add-bug-repair-mode-config,spec/changes/evo-add-freeze-inflight-repair-mutex -->

验证裁决认定真实产品缺陷后的处置通道：按 `admin.bug_repair_mode` 分流为原地打回或派生 fix-* 子 SPEC。

## 规则

### 分流
- 验证裁决采纳 `bug-found` 结论且失败被归为真实产品缺陷时，按 `admin.bug_repair_mode` 配置分流（未配置缺省 `inplace`）；分流依据不依赖 SPEC 名称前缀（`fix-` 前缀判定退役），原地打回对任何 SPEC 生效，包括名称带 `fix-` 前缀的 SPEC（不派生 `fix-fix-*`）。

### inplace 模式（缺省）
- 对父 SPEC 原地打回：① 内部字段 `_verify_fail_rounds` 递增 1 并持久化（跨重启不归零）；② 状态重置为 `implementing`（保留 branch/error 等既有字段语义）；③ 在父 SPEC `tasks.md` 末尾追加或更新「`## 验证修复`」任务段——引用 `spec/changes/<spec>/verification-report.md`、指明修复对象为报告中的「真实产品 Bug」、标注当前失败轮数；④ 后续实现与重验由既有派发循环与验证链路接管，不创建 fix-* 子 SPEC。
- 追加任务段不得改写父 SPEC 既有任务与勾选状态；重复失败递增轮数而非新建链条（族谱深度保持 0）。
- 失败轮数升级闸门：`_verify_fail_rounds` 达到模块常量阈值 3 时停止原地打回，进入升级冻结落地流程（落地受在飞修复互斥约束，见下条）；冻结落地即 SPEC 状态置 `blocked`（冻结等待人工裁决），发送 human-escalation-alerts 告警（含 SPEC 名、失败轮数与 verification-report.md 路径）；人工介入后计数器语义由人工裁决决定（人工重置即重新获得自动修复机会）。该闸门仅作用于 inplace 模式的打回计数。
- 升级冻结在飞修复互斥：闸门达阈值且该 spec 无在飞修复 run 才落地冻结。冻结落地前（`_prewrite_guard` 三查之后、写 frozen 之前）按 spec 探测双车道——impl 车道（bug-found 打回链 impl run）与 code-fix 车道（fastlane run，含 minor-defect 承接与冻结前分流两载具）；判活以活子进程树/worktree 活跃状态为准（worktree_manager 活跃锁 → has_live_attempt pgrep/流新鲜度 → pgrep worktree 兜底三级梯，模糊态保守判活；code-fix run 流不在 has_live_attempt 六前缀流判据内、以流文件新鲜度补探），不以 active_runs 计数为准（该计数不可信）；探测结构性异常 fail-open 判不在飞并 WARNING 留痕（闸门可达性优先，不楔死冻结闸门）。
- 顺延与恢复语义：任一车道在飞则本扫描周期不落地冻结——留痕「升级冻结顺延」、spec 级顺延计数 `_escalation_freeze_deferred_rounds`（STATE 字段单源 state_machine，dashboard/STATE 可观测）递增 1，在飞子进程不被击杀；顺延期间新产生的验证失败轮次照常计入 fail_history，升级证据不丢失。连续顺延达模块常量上限 2 个扫描周期仍在飞则照常落地冻结，冻结 error 注明「在飞修复等待超限（顺延 N 轮，车道 …）」。在飞 run 到达终态（失败/超时/成功）后下一周期恢复照常判定：失败/超时则冻结正常落地；成功则验证结果刷新失败面、闸门按新结果自然消解，无需冻结。双车道均无在飞时冻结照常落地。
- 顺延计数清零点两处：冻结落地（正常与超限落地均随冻结写同一原子写复位，「连续」语义不留跨 episode 残留）与验证通过落定（fastlane `VERIFIED_RESET_FIELDS` 清零集同一原子写归零）。
- 冻结写原子性：在飞探测 I/O（pgrep 兜底扫描最坏 30 秒预算）会重新拉开「复查 → 冻结写」间隔，冻结写经 `freeze_for_human` 的 `precheck_locked` 回调在写临界区内做纯读复查（脏值/已冻结/状态漂移两查），探测窗口内的并发冻结或外部推进不被盲写拉回 blocked；冻结写失败不穿透闸门，按未冻结放行且不清 fail_history（失败证据保留供下轮闸门分型，bug-found recovery 周期重评兜底）。

### derive 模式
- 按既有派生逻辑创建或复用 fix-* 子 SPEC：`fix-` 前缀逐级命名（`_resolve_fix_spec_name`）、非终态子 fix 去重守卫、族谱收敛 governor（深度/宽度限制与人工放行）均照常生效。
- fix-* 子 SPEC 完成（done）后框架自动触发父 SPEC 重验（闭环）。

## 代码锚点

- 主实现：`core/pm_engine/family.py`（升级闸门冻结分支互斥检查、`_inflight_repair_run_active` 双车道探测、`ESCALATION_FREEZE_DEFER_MAX_ROUNDS` 顺延上限）
- 单源字段：`core/state_machine.py`（`ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD`）
- 消费方：`core/pm_engine/verification/fastlane.py`（`VERIFIED_RESET_FIELDS` 顺延计数归零集）
- 守卫测试：`tests/test_freeze_inflight_repair_mutex.py`

## 溯源

- 史前基线 — bug-found 处置已确立原地打回方向：打回 implementer 修复以替代 fix 派生，打回后调度资格放行 implementer，升级告警摘要携带 SPEC 名称。
- 2026-09-05 2026-09-05-add-inplace-bug-repair（spec/archive/2026-09-05-add-inplace-bug-repair） — 契约化原地打回：失败轮数计数持久化、tasks.md「验证修复」任务段注入、3 轮升级冻结闸门与人工升级告警。
- 2026-09-12 2026-09-12-add-bug-repair-mode-config（spec/archive/2026-09-12-add-bug-repair-mode-config） — 分流依据由 SPEC 名称前缀改为 `admin.bug_repair_mode` 配置（缺省 inplace，前缀判定退役），补 derive 模式分支；升级闸门限定仅作用 inplace 计数。
- 2026-12-05 evo-add-freeze-inflight-repair-mutex（spec/changes/evo-add-freeze-inflight-repair-mutex） — 升级冻结落地前新增在飞修复互斥检查（impl/code-fix 双车道，活子进程树/worktree 判活）：任一在飞即本扫描周期顺延落地并计 spec 级顺延轮次 `_escalation_freeze_deferred_rounds`，连续顺延 ≥2 周期强制落地并注明「等待超限」；根因为冻结落地即经 frozen-terminated 击杀在飞修复 run（2026-12-03 / 2026-10-29 两起跨日事故）。
