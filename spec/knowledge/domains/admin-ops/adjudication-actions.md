<!-- knowledge: capability=adjudication-actions rev=4 sources=spec/archive/2026-09-27-add-human-adjudication-choices,spec/archive/2026-10-26-evo-add-commit-stray-wip-choice,spec/archive/2026-10-27-evo-recurring-stray-remediation,spec/changes/evo-add-adjudication-choice-coverage-and-stale-nudge -->

# 人工裁决动词

dashboard 侧的裁决动词与选择执行器（`core/dashboard/data/admin_actions.py`），承载告警选择题处置中动作层的执行语义。

## 现行规则

- `reset_verification(project_root, spec)`：人工裁定验证链输入已失真，重置验证重跑。前置校验 spec 存在且处于冻结或 blocked 态、冻结原因属验证链信号（judge_rerun_cap / 验证失败升级闸门 / env 阻塞族），否则拒绝并说明。执行序列：删除该 spec 的冻结场景与验证进度运行时文件（`.fenix/verify-progress/<spec>/` 下场景集文件）→ 清零 judge 重跑计数与验证失败轮计数（生命周期累计审计字段不清零）→ 解除冻结并按既有复位路径推进（实现分支已合并走 testing 直通道重验，否则回 ready 重实现，复用 `resolve_env_blocked_reset_path` 判定）→ 返回结构化结果（执行步骤明细与目标状态）。
- `force_advance(project_root, spec, target_status="done", note="")`：人工裁定接受现状，豁免剩余缺口推进。前置校验 spec 存在且处于冻结或 blocked 态。执行序列：解除冻结 → 推进到 target_status（缺省 done）并清 error 字段 → 裁决依据 note 写入推进留痕。blocked→done 不在状态机合法迁移表内（blocked 仅可达 ready/reviewing），推进必须走 `StateMachine.update_spec` 显式豁免通道（updates 同时携带 `frozen=False` 与 `status`，冻结剥离守卫对自带 frozen 键的更新放行），禁止为达成推进直写 STATE.md；留痕必须可追溯「人工豁免推进而非自然达成」；不触碰实现分支内容与主树工作区文件。该动词是 `/fenix-approve` 人工豁免语义在 dashboard 侧的最小等价物。
- `skip_review_gate(project_root, spec, note="")`：评审器持续基础设施失败时人工授权跳过评审门。仅对 `spec-review-incomplete` 冻结（状态 reviewing + frozen）开放；执行序列：解除冻结并将 spec 从 reviewing 推进到 ready（跳过评审门），留痕标注「人工授权跳过评审」与 note，返回结构化结果。评审否决（方向不成立）类冻结必须拒绝，不得跳过。
- `execute_adjudication_choice` 选择执行器：告警选择题的动作层统一入口，经 `resolve_choice` 解析选项后分派执行，受作用域守卫与结果前置回写纪律约束（见 [adjudication-choice-scope-guard](adjudication-choice-scope-guard.md)）。其 `commit_stray_wip` 分支（提交散件 WIP）是本模块首个对主树执行 git 写的执行器：语义为核对归属后提交主树信号清单内的散件改动（与 stash 类动作互斥，提交后清单内文件不再滞留）；执行前守卫仅受理 `signal_type=maintree_stray_wip_stale`，其余信号类型（含未注册信号与姊妹 info 信号）一律拒绝且零 git 写；文件来源限于该信号记录 evidence「文件清单(N):」段与当刻 `git status --porcelain` 的交集，拒绝任意路径；清单中已不在当刻 status 的陈旧条目静默跳过不报错（同指纹一次性告警，清单会陈旧）；交集为空返回明确 error、不产生空提交；属非 destructive（提交可回溯）不设确认门；执行结果在处置记录附提交 hash。归属判断（交互会话遗留 vs 车道漏提交）由处置程序承担，本执行器只标准化提交与留痕。
- `untrack_stray_wip` 分支（根治·散件出库）与 commit 分支同守卫契约，语义为对告警指认文件当场断根：`git rm --cached` 出库 + `.gitignore` 追加条目（已存在则不重复写、不破坏既有 ignore 规则）+ 裸 commit，三者原子成一批独立提交（不与处置中其他改动混合，可整体 revert）；signal_type 绑定守卫同款（仅收 `maintree_stray_wip_stale`，其余拒绝零 git 写）；文件来源同款限 evidence「文件清单(N):」段，与当刻 status 与索引求交——已不在 status 的陈旧条目跳过，仍在 status 但已脱离索引的视为已根治过跳过（幂等重入），可执行集合为空返回明确 error 不产生空提交；`paths` 形参仅供程序化调用方显式收窄作用面（必须为清单子集，清单外拒绝零 git 写）。执行复用 stash_guard 的 staged 子集守卫/回滚骨架（staged 名单额外放行 .gitignore——根治提交的另一半；回滚段还原出库与追加的 .gitignore，任何中止分支不残留半程改动），不打开 stash_guard「check-ignore 全须忽略」前置门（目标生成物文件本就不被 ignore，扩门会连带放开既有自愈路径暴露面）；不能用 `commit -- <paths>` 限定（路径已被 rm --cached 移出索引，pathspec 解析必 fatal）。结果记录 untrack 文件清单（untracked_files）、.gitignore 实际新增条目（gitignore_appended）与提交号（commit_hash）；提交已落库而哈希回读失败不回滚，commit_hash 置空并在步骤说明。
- `VERIFY_CHAIN_SIGNAL_TYPES`（`reset_verification` 适用域白名单）：signal_type 显式传入时按此精确判别，无 signal_type 上下文（直接动词调用）时回退 error 文本关键词判别。注册表中 action=`reset_verification` 的选项桶 MUST 与白名单同源收录（`impl_budget_exhausted` / `judge_rerun_cap` / `verify_fail_escalation` / `redispatch_loop_detected` / `inconclusive_loop` / `blocked_stuck` / `verify_env_blocked` / `env_fix_receipt_unverified`）——缺收录则桶内放行后在动词白名单被拒，选项接线形同虚设；白名单与桶同源，不新增第二份名单。
- 回归提醒车道三执行器（`execute_adjudication_choice` 动作映射，消费 signal_type=`verify_regression_missing` 全局桶）：`disable_regression_lane` 写项目 `.fenix/regression_lane.json` mode=disabled（marker 写点单源 `_write_regression_lane_marker`，仅留痕+关告警；code-fix 守卫不再发该信号但批次 fail-closed 行为不变，删除文件即恢复）；`waive_regression_missing` 写同一 marker mode=waived（回归契约守卫视同 regression 段已满足：不发射、不阻断批次，批 worker 跳过收尾回归）；`draft_minimal_regression` 按 evidence「项目名=」与 project_root 名匹配、取 created 最新一条未 handled 的 verify_regression_missing 记录清 escalated 标记（`store.update_records`；MUST NOT 批量清历史记录防重投风暴），下一轮摄取重投 Administrator 走既有 SIGNAL_RECOMMENDATION 补段流程。三者执行失败返回 ok=False 且告警保持未处理；未知 action 仍走「无执行器映射」拒绝。

## 代码锚点

- 主实现：`core/dashboard/data/admin_actions.py`（三个裁决动词、`VERIFY_CHAIN_SIGNAL_TYPES` 白名单、`execute_adjudication_choice` 分派与回归提醒车道 marker 写点）
- 守卫测试：`tests/test_adjudication_choice_coverage_stale_nudge.py`（三执行器行为、marker 写入失败 ok=False、env 桶动词接线与终态宿主拒绝）

## 溯源

- 2026-09-27 add-human-adjudication-choices（spec/archive/2026-09-27-add-human-adjudication-choices） — 建立三个裁决动词的前置校验、执行序列、留痕格式与豁免通道约束
- 2026-10-26 evo-add-commit-stray-wip-choice（spec/archive/2026-10-26-evo-add-commit-stray-wip-choice） — 选择执行器新增 commit_stray_wip 分支：signal_type 绑定守卫、清单∩当刻 status 文件约束、陈旧条目跳过、空交集拒绝空提交、处置记录附提交 hash（本模块首个主树 git 写执行器）
- 2026-10-27 evo-recurring-stray-remediation（spec/archive/2026-10-27-evo-recurring-stray-remediation） — 选择执行器新增 untrack_stray_wip 分支（根治·散件出库）：出库+.gitignore 追加+独立提交原子一批、守卫与文件约束同 commit 分支、已根治条目幂等跳过、复用 stash_guard staged 子集守卫/回滚骨架不打开其 check-ignore 前置门、结果附 untrack 清单与提交 hash
- 2026-12-05 evo-add-adjudication-choice-coverage-and-stale-nudge（spec/changes/evo-add-adjudication-choice-coverage-and-stale-nudge/） — 新增回归提醒车道三执行器（disable_regression_lane / waive_regression_missing 写项目级 marker、draft_minimal_regression 清最新一条未处理记录重投）；`VERIFY_CHAIN_SIGNAL_TYPES` 收录 env_fix_receipt_unverified
