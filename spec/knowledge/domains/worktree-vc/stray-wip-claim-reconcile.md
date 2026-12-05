# 主树散件升级告警认领收口（signal 核销与 escalation 同步降级）

<!-- knowledge: capability=stray-wip-claim-reconcile rev=4
     sources=spec/archive/2026-12-03-evo-add-stray-wip-claim-reconcile,spec/changes/evo-stray-wip-escalation-claim-closeout,spec/changes/evo-alert-disposition-closure-linkage,spec/changes/evo-stray-escalation-claim-closeout -->

maintree_stray_wip_stale 升级告警的消费端闭环：人工以提交认领主树直改形态后，周期盘点机械探测「指纹文件集全部入库」并自动核销悬置 signal 条目、同族 escalation 升级条目同步降级注写为已解待确认、aging 派生 disposition 痕迹经指纹链关联随批收口——终结「人工已处置但告警永久挂账、复发升级逐度空转消耗 admin run 处置预算、升级条目跨日悬挂占信号面」的悬置面。

## 规则

### 探测范围与文件集来源

- 探测挂 maintree_stray_wip_stale 族（signal_type 全等白名单单族）未处理（handled=False）条目，收集面覆盖 kind=SIGNAL、kind=ESCALATION 与 kind=DISPOSITION 三类（照告警自动闭环先例 [ADR-043](../../adr/ADR-043-alert-auto-resolve-condition-whitelist.md)）；disposition 无文件集，只作跟随候选、不独立判定覆盖——aging 派生痕迹经 disposition.alert_id → 同族 escalation →「指纹=」token 关联到本轮命中 signal 后随批收口，关联不上逐位保留；无 alert_id 的 admin 处置痕不纳入本探测，其闭合走 [告警台账闭合联动通路](../admin-ops/alert-lifecycle-closure.md) 的 admin_run_id 通道；姊妹 info 信号（首现/滞留）不属本族，亦不可经本能力任何写回路径触碰。
- signal 条目指纹文件集以结构化字段 `fingerprint_files` 为准（升级条目落库时写入，与 evidence「文件清单(N):」段同源）；无结构化字段的存量条目按 evidence 段回提取——提取单点 `admin_store.stray_claim_fingerprint_files`（复用段级解析 `parse_stray_wip_manifest`，禁另写路径正则双处解析）。两者皆不可得＝回提取失败，保守跳过（条目保留原状）。
- 探测只消费结构化字段或可回提取的 evidence 文本，不依赖自然语言全文理解。

### 认领判据（机械 git 事实，一问即答）

- 判据＝指纹文件集全部被条目基线（created）之后的提交覆盖（≥1 个提交、覆盖提交数不限，多波覆盖均可）且工作区该集合 clean。在本 sweeper project_root 内以只读 `git -C` 一问即答（`git log --name-only` + pathspec `:(literal)` 字面化防 glob 元字符误匹配清单外路径），不跨仓。
- 任一文件未被基线后提交覆盖（部分入库）或集合内仍有脏文件（含 untracked 出库散落形态）→ signal 条目逐位保留（handled 不变），升级节奏与人工队列可见性不变；防半处置假闭环由「全覆盖 ∧ 集合 clean」共同承担，与提交数无关。
- 人工以非提交形态处置（stash/手动删除）不命中：条目继续悬置走既有升级路径，行为等于无本能力，不构成回归。
- 探测全只读、零触碰（AdminStore 只读 + git 只读）；插桩 MUST 在盘点轮空集早退**之前**——人工提交完指纹集后恰是 tracked 空集形态，插桩在后则核销目标时点永不执行（早退不得吞掉本流判定，与白名单巡检同款红线）。

### signal 条目自动核销写回

- 命中即核销：handled=True、handled_by="auto-resolve-claim"、handled_at、resolve_note 回填最近覆盖提交 SHA（多波覆盖取最近覆盖提交）与转向话术「人工已以提交认领主树直改形态，请确认是否仍需建立 worktree 车道」。
- 写回单点 `AdminStore.auto_resolve_claim`：核销 kind=SIGNAL（signal_type 全等）且未 handled 的记录；kind 门对批内显式传入、经关联链校验的 aging 派生 disposition id 放宽（注记含覆盖提交 SHA 与人工追认位；非 aging 子集的处置留痕不入批即不受影响，处置留痕本体维持只读）；人工/既有处理记录不可覆盖，只改 handled 族字段、不伪造人工处理记录；单次排他锁内读-改-写，无可核销条目零写回（mtime 不变）。
- 消费端核销与人工后续裁决分离：核销不自动建立 worktree 车道，只在 resolve_note 转向提示人工确认（入库 commit 是机械证据，与告警生命周期「只认机械证据」宪章一致）。
- 核销后旧条目出账：退出悬置面（人工队列与悬置视图按 handled=False 收纳），不再消耗该条目的处置预算；同文件此后新产生的散件波按既有盘点口径独立告警，与本能力无关。
- 复发计数台账检索（`_prior_stray_rounds`）MUST 跳过 handled_by="auto-resolve-claim" 的记录：自动核销不是人工处置轮，计入会使下次同文件告警误带「已 N 度处置」复发根治口径（人工从未处置过该文件；untrack 根治对源码清单属仓库损伤）。

### escalation 条目跟随降级（判定跟随源 signal，不独立重判）

- escalation 升级条目在本探测中只作跟随候选，**不独立判定**：判定主体恒为其源 signal 条目——指纹文件集与 created 基线均复用该 signal 条目。MUST NOT 按 escalation 自身 created 重判覆盖：升级发射晚于认领提交时（signal 挂起期间用户先提交、宽限期后才升级出条），覆盖提交早于 escalation 基线，重判将永不命中。认领探测中 escalation 无第二出口：不存在按自身 evidence 文件集独立判定覆盖、以 handled=True 认领核销写回的路径（本能力写回面仅 signal 核销与跟随降级两段）；升级条目的 handled=True 收口终态恒由人工确认或既有兜底链（处置 run 终态收口/链上签名收口）完成。
- 跟随关联键＝evidence「指纹=」段 token（升级条目发射时逐字拷贝源 signal evidence，提取单点 `_stray_evidence_fp_token`）：本轮已判命中的 signal 条目按 token 记录最近覆盖提交 SHA（同 token 多命中取首个），同 token 的未处理 escalation 条目跟随降级。
- 关联不上（token 缺失 / 对应 signal 未命中本轮判定）→ 逐位保留原状：同域多条 signal 部分命中时仅跟随已命中条目，未命中 signal 名下 escalation 保留，走既有升级路径与人工队列。
- 降级注写「三写一保持」，写回单点 `AdminStore.demote_escalations_for_claim`：
  - severity 降为 info——退出人工待处理队列（HUMAN_SEVERITIES 只收 critical/major），记录保留可审计；
  - close_cause="degraded-by-claim" 署名（读侧审计按本值区分认领降级与既有三类闭环成因，禁止字面量散布）；
  - resolve_note＝「标的物已消解」注记，含佐证提交 SHA（由判定端随条目传入）；
  - handled 保持 False——「已解待确认」语义：升级条目可能承载需人工知晓的 critical 历史，框架不代决收口，人工确认后走既有 mark_handled 闭环。
- 写回白名单：只改 kind=ESCALATION、signal_type 全等、未 handled 的记录；disposition 留痕与已 handled 条目一律不可经本路径覆盖；排他锁内读-改-写，无命中条目零写回（mtime 不变）。
- 幂等：复查每轮重跑，重复命中时注记覆盖自身降级结果无副作用（severity 已 info 再写同值）。
- 节流位副作用属设计语义内非缺陷：确认收口前该条目仍占 unhandled_for 去重位（`admin_monitor._throttled`），同族后续升级发射受压制——「已解待确认」的自然延伸，人工确认 handled=True 即释放。

### 能力边界

- 兜底链维持现状：`close_escalations_for_run` / `close_escalations_by_chain` 只认处置 run 终态与链签名，alert_lifecycle 自愈表不含本族——升级条目在本能力之外其余悬挂形态（如生效核查未通过的 critical）仍走人工。
- 数据模型零变更：告警存储保持扁平 JSON 条目，不引入状态枚举；降级是纯字段改写，不改条目结构。

### 保守缺省

- 文件集回提取失败 / created 不可解析 / git log 不可用 / store 不可读 / 核销或降级写回失败一律跳过、条目保留，不阻断本轮盘点：不收口的代价是继续悬置（现状），误收口的代价是吞掉真问题，保守侧正确。

## 关键行为

- 单轮探测流程：读 store 取本族未处理 SIGNAL+ESCALATION+DISPOSITION 条目 → signal 条目逐条取文件集与基线时刻，escalation 与 disposition 条目只入跟随候选集 → 一次 `git log --name-only` 取回全部候选文件触碰史 → 逐条判「集合 ∩ 脏集为空 ∧ 文件 ⊆ 基线后覆盖集」→ 命中组装 resolutions（最近覆盖提交 SHA + 转向话术）+ 按 token 记录 hit_sha 映射 + aging 痕按 alert_id→escalation→token 关联并入 resolutions → `auto_resolve_claim` 批量核销 → 关联上命中 token 的 escalation 条目组装降级清单 → `demote_escalations_for_claim` 批量降级注写。插桩位置在 status 取回后、一切空集早退之前；两段写回各自失败互不阻断、条目保留。

## 代码锚点

- 主实现：core/worktree_manager/stray_wip.py（`_claim_reconcile_locked` 认领探测与 escalation 跟随候选收集、`_write_alert` 落库附 `fingerprint_files`、`_stray_evidence_fp_token` 跟随关联键提取单点、`_prior_stray_rounds` 署名互斥跳过）
- 写回单点：core/admin_store.py（`auto_resolve_claim` / `CLAIM_RESOLVE_BY` / `demote_escalations_for_claim` / `DEGRADED_BY_CLAIM` / `stray_claim_fingerprint_files`）
- 消费面：core/admin_monitor.py（escalated 未处理条目摄取豁免与 unhandled_for 去重位，核销后 handled=True 出账、降级注写后 severity=info 退出人工队列）
- 守卫测试：tests/test_stray_wip_claim_reconcile.py（核销/保守反例/插桩断言/署名互斥）、tests/test_stray_wip_escalation_closeout.py（跟随降级/无关联链 disposition 保留/部分命中不写回三例）、tests/test_alert_disposition_closure.py（aging 痕关联收口注记含覆盖提交 SHA、关联不上保留）、tests/test_maintree_stray_wip_sweep.py（盘点侧零回归）

## 溯源

- 2026-11-16 evo-add-stray-wip-claim-reconcile（spec/archive/2026-12-03-evo-add-stray-wip-claim-reconcile） — 新建本页：升级条目落库附结构化指纹清单；周期盘点挂认领探测（空集早退前插桩、全覆盖+集合 clean 判据）；存量 evidence 回提取；核销署名 auto-resolve-claim 与复发台账互斥
- 2026-12-05 evo-stray-wip-escalation-claim-closeout（spec/changes/evo-stray-wip-escalation-claim-closeout） — 探测收集面扩至同族 escalation 条目（跟随源 signal 基线不独立重判、evidence 指纹 token 关联、降级注写三写一保持、handled 保持 False 已解待确认）；确定 escalation 条目认领收口跟随语义（ADR-393）
- 2026-12-05 evo-alert-disposition-closure-linkage（spec/changes/evo-alert-disposition-closure-linkage/） — 候选收集面并入未处理 disposition（aging 痕经 alert_id→同族 escalation→指纹 token 跟随收口、不独立判定覆盖）；auto_resolve_claim kind 门对批内关联 id 放宽（注记含覆盖提交 SHA 与人工追认位）；废除「disposition 不属该收集面」边界，无 alert_id 的 admin 处置痕仍不纳入本探测
- 2026-12-05 evo-stray-escalation-claim-closeout（spec/changes/evo-stray-escalation-claim-closeout/） — 同缺口并行立项撞车裁决落库：本 SPEC 原始 delta 的「escalation 独立扫描+自身 created 基线+handled=True 认领核销」路线按 ADR-393 裁决弃用（核心两文件整体取 main 跟随降级版本、分支专属测试删除），交付语义重定向为跟随降级全绿复核；规则段据核定写「认领探测无 escalation 独立核销出口」
