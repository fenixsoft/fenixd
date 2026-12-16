# 生命周期与状态机

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本章逐个解释列表页上会出现的每个状态名：它意味着 SPEC 到了哪一环，你该做什么，框架在背后做什么，以及卡住时从哪里处置。Fenix 把 SPEC 从提出到发布的完整生命周期建模为 **11 个状态**的有限状态机，本章覆盖全部状态与合法转移，也覆盖打回与修复循环、冻结与取消保持等人工介入，以及重启恢复和 Hook。

## 状态全景

![SPEC 生命周期状态机：自动推进区从 drafted 出发，经方案评审进入 reviewing，评审通过到 ready，调度后进入 implementing，实现完成到 implemented，验证中为 testing，门禁通过到 verified，随后自动推进到 done；验证发现缺陷会进入 bug-found 并打回 implementing 形成修复环；等人工区包含 blocked 与等待 /fenix-approve 审批的 done，blocked 经人工恢复回到 ready 或 reviewing；终态为 pushed。](../diagrams/state-machine.svg)

列表页上的每个状态名都对应明确的进入与离开路径。可以把状态机当成一张交通图：括号里的中文是它在用户眼中的含义，后面各节按「看到它意味着什么 / 你需要做什么 / 框架正在做什么」逐项说明。

## 各状态详解

### drafted（草稿）

![列表页的状态标签：Done 等审批、Pushed 已推送，Mode 列标出 fast-track](../images/01-ledger-done.png)

**在列表页看到它**，说明 SPEC 刚创建，proposal、design 与 tasks.md 正在生成或已经写好、等待晋升；它还没有进入调度池。

**你这边**要做的，是打开三份文档确认方案是否符合预期；如果你把 `gates.promote_mode` 设为 `manual`，需要在 Dashboard 点「晋升 ready」或运行 `python3 bin/fenix_cli.py promote <spec>` 放行。`evo-` 前缀的自动改进 SPEC 也以 `drafted` 进入这条流水线，是否接受由你在设置页「建议改进项」里决定。

**框架这边**在生成或完善三份文档；晋升时做软化与声明 lint，把不可交付的路径声明降级为引用，并检查 Deliverables 路径与 tasks 可解析性。通过后若方案评审未跳过，进入 `reviewing`；否则直接进入 `ready`。自进化链路仅在自托管 daemon 启用，配置见[配置参考](../reference/09-config.md#self_evolution框架自进化)。

### reviewing（方案评审中）

**在列表页看到它**，说明独立的 spec-review Agent 正在阅读 SPEC 的 proposal.md、design.md 与 tasks.md，对方案的**目的适配性（goal-fit）**、**漏洞（hole）**与**回归风险（regression）**做单轮只读评审。

**你这边**多数情况下不用操作，等它给出结论即可；如果评审否决或评审没跑成，SPEC 会冻结转人工，见下文 `blocked`，你读完 error 里的原因、修订方案后在 Dashboard 解冻，它会自动重新进入评审。

**框架这边**会给出结论。`approved`（方案可行）与 `repaired`（评审者已就地修补）会进入 `ready` 并接实现调度；`rejected`（存在方向性风险）会停在 `blocked` 等待人工裁决，error 带 `spec-review-rejected:` 前缀。评审 run 未通过结果硬门或写入边界校验时计为「未完成」，自动重试，累计 3 次（含首次）仍未跑成也会冻结转人工，error 带 `spec-review-incomplete:` 前缀。

> **跳过白名单**：仅当四项全部命中时跳过评审，直通 `ready`，四项分别是 `mode == fast-track`，能力目录数不超过 1，Deliverables 声明条目数不超过 3，以及名称非 `evo-` 前缀；`evo-` 是硬否决项。`gates.spec_review_mode: never` 时完全关闭评审，所有 SPEC 走 `drafted → ready` 直通。

### ready（就绪）

**在列表页看到它**，说明设计已经完成，SPEC 正在等待调度；被熔断后经人工恢复也会回到这里。

**你这边**通常什么都不用做。如果长时间停在 `ready`，先确认并发槽位是否占满，是否设了未到期的 `start_after` 或待人工激活，是否处于冻结态，现象与处置见 [FAQ 第 1 条](../runbooks/12-faq.md#1-spec-停在-ready-不派发)。想把实现推迟到指定时间或等人发话，可以先设 `start_after`，值为 `manual` 时永不自动拾取，需在 Dashboard 手工激活。

**框架这边**由 PM 引擎按优先级把它派发出去，条件满足即进入 `implementing`。

### implementing（实现中）

**在列表页看到它**，说明 implementer 或 fast-track、repair 与 code-fix 通道正在独立 worktree 中编写代码，或正在修复 merge 冲突。

**你这边**一般不用操作。想立刻停下整个 SPEC，可在 Dashboard 冻结，这会终止其名下所有在跑的 Agent，现场经 WIP checkpoint 保全；只想取消当前这一次 run，可以取消它，SPEC 会进入取消保持态，之后用「恢复运行」解锁。若因预算耗尽进入 `blocked`，看 error 决定是否调整配置、修改方案或人工恢复。

**框架这边**派发实现 run；实现成功后在 merge-back 之前把本轮实现分支写入 STATE，再合并回主树并转入 `implemented`。离开这里的去向如下：实现完成转 `implemented`；重试转回 `ready`；达到实现尝试预算或被人为冻结则进入 `blocked`。merge 冲突会转入 repair 通道在原实现分支上修复。

### implemented（已实现）

**在列表页看到它**，说明代码已经合并回主树，等待验证流水线启动。

**你这边**通常不用操作，确认项目的 `verify.yaml` 契约可用即可，编写方法见[验证体系](../guides/05-verification.md)。

**框架这边**在验证流水线启动后转入 `testing`，期间 planner-plan 规划验证场景，verifier 构建并启动被测实例、执行场景并生成报告。

### testing（验证中）

**在列表页看到它**，说明验证者正在构建、启动被测实例并逐条执行验证场景。

**你这边**一般不用操作；若验证反复失败、卡住或结果可疑，按 [FAQ 第 5 条](../runbooks/12-faq.md#5-验证反复失败且修复无效)排查，或冻结/取消该 SPEC。

**框架这边**按「构建 → 启动 → 就绪探针 → 执行场景 → 生成报告」运行流水线，结束后由门禁法官判定，通过转 `verified`，发现缺陷转 `bug-found`；被测实例不可达或报告缺失时门禁会拦截，不推进状态。

### verified（已验证）

**在列表页看到它**，说明门禁已经判定验证通过，SPEC 即将自动推进到 `done`，除非 tasks.md 里还有未勾选的任务把它拦在这里。

**你这边**要处理的是任务缺口。如果它因任务缺口停在 `verified`，error 带 `task-gap:` 前缀，例如 `task-gap:未完成任务：4.5、5.1`，这属于结构性形态，不算故障：文档、Dashboard UI 以及补充测试类任务本来就没有验证场景，验证全绿与任务书未完成可以并存。你确认缺口任务确实需要补做时，在 Dashboard「修改状态」弹窗的「回炉」区块确认，或运行 `python3 bin/fenix_cli.py reflow <spec> [--project <path>]`，把 SPEC 复位到 `ready` 重新派发实现者。非 `verified` 状态，error 不是 `task-gap:` 前缀，已冻结或重复调用，都会被拒绝并给出原因。

**框架这边**会在 `verified → done` 推进前过任务完成度门禁；有未勾选数字任务且实现者没有完成记录时，门禁以 `task-gap:` 前缀把它拦在 `verified`，没有缺口则自动推进 `done`。回炉会把状态改回 `ready` 并清空 error，不动实现尝试预算计数、冻结/解冻与定时拾取字段；缺口任务仍为未完成，daemon 随后重新派发实现者承接剩余任务，重跑成本如实计入实现尝试预算，并在 `.fenix/PROJECT_LOG.md` 追加可追溯记录。

> **门禁逃生门**：验证完成度门禁发现验证进度不完整，也就是已完成场景数小于总数时，框架会自动把 SPEC 回退到 `testing` 断点续跑；这条转移只由门禁自动触发，你在 Dashboard 或 CLI 不能直接执行它，也无法用它绕过验证门禁。

### bug-found（发现缺陷）

**在列表页看到它**，说明验证发现了缺陷且验证报告闸门放行，SPEC 进入修复循环。

**你这边**一般不用操作；如果 fix 反复修不好，按 [FAQ 第 5 条](../runbooks/12-faq.md#5-验证反复失败且修复无效)检查根因。

**框架这边**派发 `fix-<name>` 修复分支给 implementer 原地修复，修复完成后直接回到 `implemented` 重新验证，修复重派时回到 `implementing`。fix 族谱有深度与宽度上限，默认深度 3、宽度 2，防止无限派生；越界会触发 `family_explosion` 困境信号转人工处置。

### blocked（阻塞）

**在列表页看到它**，说明这是唯一的「等人工」态，自动链已经不在这里继续推进。Dashboard 用「冻结」与「阻塞」标签来区分语义，详见下文[blocked 的两种语义](#blocked-的两种语义)。

**你这边**看到「冻结」标签，按 error 里的原因处理，评审否决就修订方案，预算耗尽看预算，内容缺失补内容，然后在 Dashboard 解冻或恢复；看到「阻塞」标签，先确认 admin 巡检是否已自动介入，长时间没动静可以点「呼叫 Admin」手动唤起 administrator，或按 error 提示处置。

**框架这边**不再改写冻结项，任何自动链路都跳过它，admin 巡检也一样；普通阻塞由 admin 巡检超时后唤起 administrator 自动修复。任何进入 `blocked` 的停摆都会被明确归入冻结或阻塞之一，不会出现既没冻结也不需要 admin 的裸阻塞。

### done（完成）

**在列表页看到它**，说明验证已通过，SPEC 停在最终审批前等你放行。

**你这边**运行 `/fenix-approve` 审阅实现差异并推送远程仓库；暂不推送可以让它留在 `done`。如果你把 `gates.approve_mode` 设为 `auto`，框架会自动推送跳过确认。

**框架这边**在等待人工审批或自动推送，审批通过并推送后转入 `pushed`。Hook 可以在进入 `done` 时触发你配置的动作，见[状态变化事件与 Hook](#状态变化事件与-hook)。

### pushed（已推送）

**在列表页看到它**，说明已经到达终态，交付物已经推送远程仓库，SPEC 生命周期到此结束。

**你这边**可以用 `/fenix-archive` 把 SPEC 目录归档；之后按[推送之后](../scenarios/35-after-push.md)做知识回填与复盘。

**框架这边**不再参与调度；进入该状态时仍会发布状态变化事件，供 Hook 执行收尾动作。

## 完整合法转移表

| 当前状态 | 可转移目标 |
|---------|-----------|
| drafted | ready, reviewing |
| reviewing | ready, blocked |
| ready | implementing |
| implementing | implemented, ready（重试）, blocked（熔断或冻结） |
| implemented | testing |
| testing | verified, bug-found |
| bug-found | implementing（修复）, implemented（fix 后重验） |
| blocked | ready, reviewing |
| verified | done |
| done | pushed |
| pushed | （无，终态） |

## 打回与修复循环

验证失败后 SPEC 进入 `bug-found`，开始修复循环：

1. 验证报告说明缺陷根因；
2. 派发 fix 分支（`fix-<name>` 后缀）给 implementer 修复；
3. 修复完成 → `implemented` → 重新走验证流水线；
4. 验证通过 → `verified` → `done`。

> fix 族谱有深度/宽度上限（默认深度 3、宽度 2），防止无限派生。越界触发 `family_explosion` 困境信号转人工处置。

## 冻结与解冻

冻结通过 Dashboard 的 SPEC 冻结操作触发，人工冻结没有 CLI 子命令；状态写入 `blocked`，附带 `frozen: true` 标记与规范前缀的 error。冻结会立即终止该 SPEC 名下所有在跑的 Agent，评审与验证、实现与修复等都在内，现场经 WIP checkpoint 保全；冻结期间所有自动链路对状态的改写都会被挡住，唯一出路是解冻。解冻同样在 Dashboard 完成，可在 SPEC 行点「解冻」动作，或在冻结管理弹窗里解除定时，定时冻结到期由 daemon 自动解冻；解冻会恢复冻结前状态并清空 error，对未冻结的 SPEC 执行解冻不会有任何效果，可以放心调用。解冻后若保留分支上还有未合并提交，框架会自动在保留分支上续做，无需从零重做。

![账本行的操作菜单：文档、修改状态、呼叫 Admin、调整优先级、设置拾取时间与删除](../images/03-row-menu.png)

## 取消保持态

人工取消运行中的 run 后，SPEC 进入**取消保持态**，不会被立刻重新调度；STATE 记下「有人有意让它停下」的标记，状态本身不翻转。

- **有意等待，不是故障**：daemon 重启回落、孤儿清理以及重派扫描与 admin 巡检都会跳过保持态 SPEC，不复位也不重派，不递增重验计数，也不会因为停着不动被判成卡住。
- **与冻结并列**：取消保持与冻结是互不读写的独立标记；对冻结中的 SPEC 执行终止操作时，会先清掉取消保持标记。
- **唯一出路是显式复位**：Dashboard SPEC 详情行的「恢复运行」动作，见 [Dashboard 操作手册](../guides/08-dashboard.md)，是保持态的正规出口，它会先判断能否保留实现分支，命中则保留分支续做、清零相关计数并即时唤醒派发，未命中则降级为普通重派。终态 SPEC，也就是 `done` 或 `pushed`，以及冻结或非保持态的 SPEC 调用它会被直接拒绝，不做任何改动。

持久化与恢复细节见[取消保持的持久化与恢复尊重](../../../spec/knowledge/domains/recovery-continuity/cancel-holdstate-durability.md)与[取消保持 SPEC 的恢复运行动作](../../../spec/knowledge/domains/recovery-continuity/cancelled-spec-resume.md)。

## blocked 的两种语义

`blocked` 是唯一「等人工」态，但它承载的停摆分属冻结与阻塞，语义完全不同。每次写入 `blocked` 时，停摆都会被显式归入下表某一行，不会产生两者皆无的裸阻塞；新增的停摆项也按同一判据自行归类。

| 分类 | 标记 | 判据（admin 能不能自动修复） | 你会看到什么 / 谁来处理 | 常见停摆项 |
|------|------|------------------------------|--------------------------|------------|
| **冻结转人工** | `frozen: true` + 人工升级告警 | 不能：需要你在场决策（改方案、撤案、判断是否值得再跑、改配置） | Dashboard 渲染「冻结」标签，人工升级告警通知你；admin 巡检跳过冻结项，不唤起 administrator | 评审否决、评审尝试耗尽、预算耗尽、内容缺失、环境阻塞 ≥2 轮、重启重验超限 |
| **阻塞待 admin** | 不写 `frozen` | 能：admin 可以自动修复（改环境、起草契约、清 git 状态） | Dashboard 渲染「阻塞」标签；admin 巡检超时会唤起 administrator 介入 | merge-back 熔断、契约缺失、环境阻塞单轮、交付物守卫终审 |

**判据是唯一的**：对某类停摆，看 admin agent 对它有没有可操作杠杆，没有杠杆就归冻结转人工，即 `frozen=true` 且发人工升级告警，二者成对、不可分离；有杠杆就归阻塞待 admin，不写 frozen。判据不依赖文案，只看杠杆归属。

**成对写入**：冻结转人工的状态、冻结标记、error 文案与人工升级告警由统一入口一次写完，冻结与告警成对生成，不会出现只冻结不通知的静默冻结。阻塞类站点不写 frozen，保持由 admin 巡检介入。

### 评审类冻结的恢复：解冻而非 re_review

评审否决或评审未完成导致冻结的 SPEC，error 里会标明原状态是 `reviewing`。人工修订方案后，直接在 Dashboard 解冻即可：框架解析「原状态 reviewing」后恢复到 `reviewing` 并自动重新派发评审，评审的运行记录已在冻结时清空，重派没有残留。**「重新评审」入口对冻结中的 SPEC 保持拒绝**，评审类冻结只能走解冻，重新评审不适用于冻结中的条目；只有未冻结的历史评审 blocked 条目仍可使用「重新评审」。细节与判定规则见[评审结论消费与中断恢复](../../../spec/knowledge/domains/spec-lifecycle/spec-review-recovery.md)。

> 告警的存放、分级与自动闭环见[治理与保障](../guides/07-governance-safeguards.md#告警系统自愈无法覆盖时升级人工)：冻结转人工的告警（severity major 及以上）进入人工待处理队列，SPEC 解冻离开 `blocked` 即自动闭环。

## Daemon 重启中断恢复

SPEC 处于中断状态，也就是 `implementing`、`testing` 或 `reviewing` 时，daemon 重启会按状态自动回退：

- `implementing` → `ready`：清空陈旧的 run 字段并重置重试计数，重新进入调度池；可保留分支时走保留分支续做；
- `testing` → `implemented`：只清空测试 run、保留实现分支记录，验证流水线全新重入；重启重验计数超预算则冻结转人工；
- `reviewing` → `drafted`：清空评审 run 引用与尝试计数，重新进入晋升链。

这是设计行为，不是数据丢失。中断状态的 SPEC 本来就没有完成本轮 run，停着只会卡死调度。

**保留分支续做 vs 清空重建**：`implementing` 中断时，如果相对主干有未合并提交，框架会保留本轮实现分支并标记为恢复续做，在保留分支的 worktree 里接着做，不会从零重派；只有确认零提交、分支缺失或载体不可用时才清空重建，并在日志与告警里留下记录。找回分支的判定按顺序回落：先看 STATE 里记录的 `branch`，再查在册 worktree 的事实查询，最后枚举 git 分支命名空间。细节见[恢复分支锚点](../../../spec/knowledge/domains/recovery-continuity/recovery-branch-anchor.md)与[恢复连续性能力域](../../../spec/knowledge/domains/recovery-continuity/_domain.md)。

**fast-track 通道的恢复续做**：`mode: fast-track` 的 SPEC 重启恢复时也走同一套保留续做逻辑，在保留分支的 worktree 里从 tasks.md 首个未勾选项继续，不新建分支，也不重做既有成果；载体不可用时降级为普通全新派发并留下告警。细节见[fast-track 恢复续做](../../../spec/knowledge/domains/recovery-continuity/fasttrack-recovery-resume.md)。

**repair 修完待重新合并**：repair 通道运行期间状态保持 `implementing`；修复成功后、重新合并进主树之前会落「待重新合并」标记并记录分支。daemon 重启见到这个标记时，直接完成合并并推进到 `implemented`，不会重新派发 implementer、也不经过 `ready` 窗口；重新合并失败则清掉标记并回落保留分支续做路径，由下一轮 run 的正常 merge-back 走冲突处理或熔断。细节见 [merge-back 原位修复](../../../spec/knowledge/domains/worktree-vc/mergeback-inplace-repair.md)。

**评审冻结的恢复**：评审类冻结的人工恢复是修订方案后解冻，解冻后自动回到 `reviewing` 重新评审；未冻结的历史评审 blocked 才走「重新评审」。细节见[评审结论消费与中断恢复](../../../spec/knowledge/domains/spec-lifecycle/spec-review-recovery.md)。

## 门禁判定

验证流水线结束后，门禁法官（planner-judge）依次做两项判定。

1. **应用可达性门禁**：被测实例不可达且场景全失败时不判定为通过，防止拿陈旧产物交差；
2. **验证报告门禁**：报告缺失或缺少场景结果时阻止推进 `bug-found`，防止伪失败级联。

> 门禁无法在 CLI 或 Dashboard 直接绕过。`verified → testing` 这条回退只有门禁自身会自动调用。

## STATE.md 与时间轴

每个 SPEC 的状态字段、优先级，以及创建与更新时间、run 引用和 error 等信息都记录在项目的 `.fenix/STATE.md` 中，格式详见[文件与数据地图](../reference/10-artifacts.md)。时间轴可以在两处查看：Dashboard「运维记录」页展示 Administrator 活动时间线，`/fenix-process <name>` 展示单个 SPEC 的时间线。

## 状态变化事件与 Hook

SPEC 每次状态变化，包括 Dashboard 处置与人工冻结这类跨进程写入，都会在 5 秒内发布状态变化事件，事件类型即目标状态，共 11 个，另含项目级伪事件 `all-done`，全部 SPEC 到达终态时发布。你可以用 hook 订阅这些事件，在 SPEC 进入指定状态时自动执行动作，例如重启 daemon / dashboard，git 提交与推送，webhook 通知，或任意 shell 命令。订阅分全局与 SPEC 级两级，配置存于 `.fenix/config.yaml` 的 `hooks` 段，30 秒热更新生效；完整配置见[配置参考](../reference/09-config.md#hooks)，操作入口见 [Dashboard 操作手册](../guides/08-dashboard.md)，执行审计见[文件与数据地图](../reference/10-artifacts.md)。各动作的事件语义细节见 [SPEC 事件钩子](../../../spec/knowledge/domains/spec-lifecycle/spec-event-hooks.md)。

> 不要在 hook 动作里修改 SPEC 状态，状态变化会再次发布事件形成自激循环；框架不对 hook 做熔断，只能靠审计与告警事后暴露。

## 相关文档

- [工作原理](02-concepts.md) — 闭环流程、模式与你做的决定
- [验证体系](../guides/05-verification.md) — 验证流水线与门禁判定细节
- [治理与保障](../guides/07-governance-safeguards.md) — 预算与熔断规则、人工恢复
- [故障排查](../runbooks/12-faq.md) — SPEC 卡住怎么办
- [问题反馈与支持](../runbooks/27-get-help.md) — 自查后仍解决不了时怎么求助
