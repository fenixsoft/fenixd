# 治理与保障

> 最后更新：2026-12-03 ｜ 适用版本：≥ v0.2.30

本篇把「框架靠什么保证不出事」与「这些机制背后的数值口径」放在一起讲，读者无须在两篇之间来回跳转。**保障机制**一节按纵深防御层次说明五类机制——声明 lint、门禁、运行时守卫、自愈链路、告警系统——每类机制防御哪类真实事故、怎么工作、在哪拦截、违规后果是什么；**调度治理规则**一节给出预算多少、退避几秒、告警几级流向谁等可配置数值，以及调度节拍、评审门禁、人工放行等流程规则。两节互相引用而不重复：原理与参数分层，同一份数值只在治理规则节完整呈现。

## 保障机制

框架不可能永远正常运行：模型可能写错文件路径、验证场景可能被环境问题污染、实现 Agent 可能陷入无效重试。Fenix 为此构建了一套纵深防御体系：从 SPEC 注册那一刻起，每一类可能出事的环节都被多层机制覆盖，内层拦截确定性错误、外层兜住意外情况，机制之间以失效模式而非正常流程衔接，当上一层漏过时，下一层一定接住。本章按防御层次讲述五类机制：声明 lint 在提交前拦截格式与路径错误；状态机转移门与产物硬门在关键节点做确定性校验；运行时守卫在 Agent 执行期间实时拦截越权操作；自愈链路在异常中断后自动恢复到可调度状态；告警系统在自愈无法覆盖时升级人工。每类机制都讲清它防御哪类真实事故、怎么工作、在哪拦截以及违规后果。需要了解具体预算数值、退避秒数、告警阈值等运维口径时，见本篇下一节「调度治理规则」。

### 声明 lint：在错误进入流水线之前拦截

SPEC 进入 `drafted` 状态后、被晋升为 `ready` 之前，框架执行一轮声明 lint，这是纵深防御的第一道门。这道门要拦住的不是代码 bug，而是「SPEC 自身的交付声明写错了」：路径用了占位符、`kind: modify` 指向了一个不存在的文件、或者写的是仓库外的绝对路径。这类错误如果放过，后续整个实现 run 都会在收工守卫对账时白白失败，浪费一轮 Agent 运行预算。

声明 lint 的核心逻辑在 `core/deliverables.py` 的 `lint_declared()` 函数中，它解析 tasks.md 的 `## Deliverables` 段，逐条校验六个确定性规则：路径含 `<`/`>` 模板占位符（守卫会静默跳过该条目，形同虚设）、`kind: modify` 指向主树目录而非具体文件（目录无法按 blob 精确对账）、`kind: modify`/`kind: reference` 指向的路径在主树不存在（modify 语义即修改既有文件、reference 即引用既有文件，不存在即声明有错）、`kind: new` 在仓库内有唯一 basename 命中时判疑似笔误（零或多命中 fail-open 交由后续层兜底）、`kind: modify`/`kind: new` 的路径被 `.gitignore` 排除（在任何分支均不可交付），以及路径解析后不在项目根内（仓库外路径不可交付）。六条规则都只拦确定性无效形态，lint 自身故障一律 fail-open，不因 lint 本身的 bug 阻塞流水线。

除了交付路径 lint，`lint_tasks_parseable()` 还校验 tasks.md 的分组标题是否符合 `## <编号>. <标题>` 格式（编号后的点号可选，`## 1 标题` 亦合法）。这不是死板的格式要求，而是因为下游的任务进度跟踪器依赖分组正则解析（与 `core/dashboard/data/tasks.py:parse_tasks` 的分组正则同源；`bin/fenix_process.py` 已改为经 dashboard data 门面消费，不再持有自有实现），无法解析的 tasks.md 意味着整条流水线的任务进度会丢失。

两道 lint 的编排由 `core/pm_engine/promotion.py` 的 `promote_drafted()` 统一完成：先执行晋升前软化（把 gitignored/仓库外路径的声明自动降级为 `kind: reference`，消除不可满足条目），再依次跑声明 lint 和 tasks 格式 lint，最后做出晋升判定。软化的目的是减少误拦：有些路径确实是不可交付的（比如 `.fenix/config.yaml` 被 gitignore），但它们在 tasks.md 中的原意是「引用」而非「新建」，自动修正 kind 比阻塞晋升更合理。软化结果写入 `DisputeAuditStore` 供事后审计。

最后，PreToolUse hook `planner-scenario-batching.py` 在出题阶段实施一道特殊的落盘守卫：验证场景首次写入 test_scenarios.json 时，所有场景的 steps 和 assertions 必须为空数组（纯骨架形态）。这个守卫解决的是 LLM 违反提示词指令、一次性写入全量带肉场景导致出题进度条长时间卡在 0% 的问题：迫使 Agent 先落骨架，再分批补全，让前端进度条能实时反映推进。

### 门禁：在关键节点做确定性校验

如果说声明 lint 是「提交前拦截格式错误」，那门禁就是在 SPEC 生命周期的每个关键节点上做结构化的确定性校验，不依赖 LLM 判断，只读数据结构是否合规。门禁覆盖三个维度：状态机转移门控制状态流转的合法性、产物硬门校验验证报告的分类与证据完整性、环境门在验证环境异常时阻止误判。

#### 状态机转移门

SPEC 的 11 状态生命周期（`drafted` → `ready` → `reviewing` → `implementing` → `implemented` → `testing` → `verified`/`bug-found` → `done` → `pushed`，以及 `blocked`）由 `core/state_machine.py` 中的 `SpecStatus` 枚举和 `transition()` 方法管理。每一次状态转换都是一个门禁点：非法转移（比如从 `done` 直接跳回 `ready`）会被状态机拒绝，STATE.md 不会写入不一致的状态。人工冻结是状态机的另一道门：当管理员在 Dashboard 或 CLI 中冻结一个 SPEC 时，`FROZEN_FIELD` 被写入 STATE.md 的 entry 中，此后所有自动链路对 status 的改写在 `update_spec()` 内被统一拦截（82 个调用点一次性收口），冻结期间 SPEC 稳定在 `blocked` 状态，不参与调度，不被自动恢复。冻结还支持定时解冻（`frozen_until` 字段），超时后自动解除。

**冻结即停在跑 agent（add-freeze-stop-inflight-agents）**：冻结不仅挡住派发边界，还终止该 SPEC 名下**已经在跑**的 agent（评审 reviewer、实现 implementer、验证 verifier、修复 repair、fast-track 等全部经 dispatch 收口的角色）。runner 轮询环（1 秒粒度）在人工取消旗标检查旁直接读 STATE 的 `frozen` 字段，命中即：先对当前 worktree 做一次 WIP checkpoint（锚点 `freeze-hold`）保全未提交现场 → `terminate()` → 最长 10 秒宽限 → 存活则 `kill()` → 向 run 产物追加 `frozen-terminated` 终态行 → 走独立 `FrozenTerminatedError` 通道（与人工取消 `RunCancelledError` 并列、互不干扰）。被冻结终止的 run 不重试、不重派、不翻转 status；STATE 写入 `_frozen_hold` 标记（与 `_cancelled_hold` 并列、互不读写），保留 `branch` / `implementer_run` 锚点。

**解冻自动续做**：解冻（`unfreeze_spec`）时若检测到 `_frozen_hold` 且保留分支相对 main 有未合并提交，走与 daemon 重启恢复（`interrupt-recovery-preserve`）**同源**的保留判定——保留 `branch` / `implementer_run`、置 `_recovery_resume: True`，dispatch 拾取后在保留分支的 worktree 上 resume 续做（而非从零新建分支）。无分支/零提交/载体不可用时清 `_frozen_hold` 走普通重派（从零），并 WARNING 留痕。

**删除先停后删**：删除（软删除）一个 SPEC 前，框架先请求终止其名下全部在跑 run，并有界等待终态（每 run 宽限 10 秒 + 总上限），终态齐备后才移动目录/剔除 STATE 条目；等待超时仍返回失败且**不产生半删状态**。API 侧为异步受理：有在跑 agent 时写 `.fenix/spec_delete_request.json` 信号返回受理结果（`stopping: N`），由 daemon 主循环消费完成停止+删除；无在跑 agent 时保持同步软删除。daemon 未受 supervisor 托管时拒绝受理（信号无人消费）。

#### 产物硬门

验证引擎完成场景执行后，planner-judge 对报告做增强（为每个非 PASS 场景补 classification 与 evidence），然后 `core/verdict_check.py` 的 `validate_report()` 对增强后的报告做硬校验：每个非 PASS 场景必须有合法的四分类（`product-bug`/`test-defect`/`flaky`/`env`）、至少一个证据维度（失败断言列表 / 截图路径 / 首个失败步骤），以及完整的 `assertion_triage` 数组：每条失败断言必须被单独归类并附非空证据。`assertion_triage` 是逐断言归因的核心数据结构：一个场景有 3 条失败断言，就必须有 3 条归因条目，缺一不可。这是为了防止「一条产品缺陷被淹没在整体豁免里」的假阴性事故。

归因后的强制状态映射（`enforce_status_mapping()`）是产物硬门的第二道防线：`product-bug`/`test-defect` 分类的场景，如果 status 不是 `failed`，框架会强制改写为 `failed` 并在报告中标注「已修正」。这条规则不信任 LLM 输出的状态值，分类为产品缺陷却标注为 warning 的报告会被机械纠正，确保产品缺陷不会以 warning 状态逃逸到后续环节。

洗白不变量检查（`whitewash_violations()`）是产物硬门的第三道防线：如果全部场景都失败（0 通过）却要判 `verified`，或者 env 分类的失败场景要被当作豁免理由放行，这两类操作都会被拒绝。前者拦住的是「全部失败却声称验证通过」的自相矛盾报告，后者拦住的是「遇到环境问题就不测了」的逃避行为。

Fast-track 模式下，`validate_fast_track_result()` 对 `.fenix-run-result.json` 做三要素校验：结构完整（场景/结果/判定字段齐全）、场景全量执行（设计集 ID 与执行集 ID 逐字一致，防止静默遗漏）、逐场景证据存在（每个非 PASS 场景必须带 classification 和 evidence）。设计集与执行集的一致性校验确保 Agent 不会悄悄删掉失败场景来美化结果。

与产物硬门并列的还有两道读侧门禁：planner 裁决结果（`plan-ready`/`verified`/`bug-found`/`scenario-repaired`）的读取按状态白名单校验（`core/pm_engine/verification.py`），白名单外或不可解析的结果一律 fail-closed 视为失败，不当作推进依据，这是「读侧不信任、宁可阻断也不虚假推进」的同一原则。验证报告写回侧同样 fail-closed（`core/verify_report.py`）：结构化数据不可用时不写空报告，而是阻止状态推进。

归因级别由框架侧机械计算（`compute_attribution_level()`），不依赖 LLM 模型的判断能力：有算法标签（blank_screenshot/low_contrast）或有截图加失败断言归因时判为 evidence-backed，涉及视觉现象但无截图佐证时判为 pending-visual，其余判为 speculative。当全部驱动打回的场景归因级别均为 speculative 时，`should_suppress_bug_found()` 会抑制 bug-found 打回：框架拒绝带推测信号的修复派发，宁可转重验或写 error 待人工复核。批量归因查重（`check_batch_attribution_dedup()`）则防止多个场景被套用完全相同的硬编码归因文本。

#### 环境门

`core/verify_engine/env_gate.py` 解决的是另一类问题：验证场景失败了，但失败原因不是产品缺陷，而是验证环境本身的问题，比如 mock 步骤斩断了 SSE 推流导致页面 DOM 永不更新、被测实例失联、或者 CSR 应用冷启动白屏。这类失败如果被当作产品缺陷处理，会触发不必要的 fix 子 SPEC，白白消耗实现预算。

环境门在场景结算后做后置分类：对每个失败场景检查其步骤序列，如果步骤含 `mock_api` 操作且失败项是纯等待超时（Playwright 统一超时文案），同时环境探针（`probe_http_health()` 依次探测根路径、`/api/state`、`/api/overview`，任一返回 2xx/3xx 即视为连通）确认实例失联，场景状态被降级为 `blocked-env` 而非 `fail`。对于连接失败（API/SSE 步骤的 `error_type` 为 `connection_failed`），同样走探针确认路径降级。白屏是客户端渲染维度的证据，即便服务探针正常，`first_frame_ok is False` 的步骤也会直接降级为 `blocked-env`，因为白屏的事实不因服务端健康而被推翻。

降级为 `blocked-env` 的场景不进入产品归因管道，而是由 pm_engine 的 `_escalate_env_blocked()` 通道升级送人工复核。这确保了环境问题不会被静默当作产品缺陷处理，也不会因为简单放行而掩盖前端渲染崩溃等需要人工诊断的问题。

### 运行时守卫：Agent 执行期间的实时拦截

门禁在 SPEC 状态转换的关键节点拦截，运行时守卫则在 Agent 执行期间持续守卫。守卫分两类：工具层面的 PreToolUse hook 在 Agent 每次调用文件操作工具时检查，流水线层面的收工守卫在实现 run 结束时对账。

#### PreToolUse hook 拦截

`core/agent_runner/runner.py` 在启动 Agent 子进程时，通过环境变量注入与 settings 注入构建两层运行时守卫。

第一层是 worktree 隔离守卫（`block-main-tree-write.py`）。当 Agent 在 worktree 中运行时，`FENIX_RUN_PROJECT_ROOT` 和 `FENIX_RUN_WORKTREE` 环境变量被注入（`core/agent_runner/harness/claude_adapter.py` / `harness/dsh_adapter.py`），PreToolUse hook 在 Agent 调用 Write/Edit/NotebookEdit 工具时拦截：如果目标文件路径解析后指向主树（而非 worktree），hook 返回 `deny` 并在纠偏提示中给出 worktree 内的相对路径。路径穿越逃逸（用 `..` 逃逸出 worktree）同样被拦截。这个守卫防住的是一类真实事故：Agent 被 skill 注入文本锚定为项目根的绝对路径后，39 次写盘全部落主树、worktree 零改动。没有这道守卫，这类事故完全无感，直到用户发现主树被改。

第二层是图片读取守卫。`.fenix/agent-settings.json`（在 `core/agent_runner/runner.py:2265` 构造）注入 PreToolUse hook `block-image-read`，阻止 verifier/planner 读取 PNG/JPG 文件。当模型不支持图像输入时，读截图会把图片送进对话导致 400 错误整轮失败。

第三层是场景出题分批守卫（`planner-scenario-batching.py`，前文已述）。这三层 hook 各自独立，互不耦合，任一触发都不影响其他两层的守卫行为。

#### 收工守卫

实现 Agent 完成代码编写后、提交前，收工守卫对账三件事：零变更守卫检查 run 内是否产生了新提交，声称成功但既无新提交也无 Edit/Write 工具调用的 run 被判定为失败并重新派发；交付物守卫提取 tasks.md 的 Deliverables 声明（`core/deliverables.py:extract_paths()`），逐条检查声明路径是否在分支上真实存在，缺件阻塞收工；修复轮次预算：同一失败链的修复轮次受代码常量约束（`MAX_REPAIR_ROUNDS_PER_FAILURE = 2`，`core/pm_engine/dispatch/__init__.py`），超限回落常规重派通道；fast-track 硬检查判定 bug-found 时自动升级 full 模式（`_escalate_to_full_mode`），实现 run 的启动次数另受 `agents.impl_run_budget` 预算收口（耗尽转 `blocked` 交人工）。三道对账都是确定性机械检查，不依赖 LLM 判断。

**交付物路径修正写「生效命中层」（relocation writeback）**：judge 裁决「声明路径是笔误、实际路径是 X」这类修正时，写回目标不是固定主树，而是按**生效声明命中层**判定（`core/deliverables.py` 的 `resolve_writeback_target`）：声明在 worktree 内生效 → 修正写入该 worktree 并随分支提交；命中主树声明 → 写主树（同源写入不算错层）；声明只存在于分支（不可写层）→ 走 dispute 审计核销（凭据记录 relocation old→new 映射，或 judge 判定的 actual_path）。修正落地后按守卫读取基准（worktree > branch > main）复检，读回仍是旧路径即判修正未生效；同一族路径反复出错触发独立持久化的熔断计数，防止修正循环空转。

### 自愈链路：异常中断后的自动恢复

即使有 lint、门禁和守卫，运行时仍会出现 Agent 崩溃、daemon 异常退出、worktree 残留等情况。自愈链路的目标是在不丢失状态、不烧浪费钱的前提下，把这些异常自动修复到可继续调度的状态。

#### Boot recovery：daemon 重启后的状态回退

daemon 由 `fenixd_supervisor.py` 托管，异常退出后自动拉起。重启时，`core/pm_engine/engine.py` 的 boot recovery 逻辑（`recover_interrupted`）把所有处于 `implementing`/`testing` 中断状态的 SPEC 自动回退为 `ready`，同时清空陈旧的 run 字段、重置重试计数，重新进入调度池。这个回退是设计行为而非数据丢失：中断状态的 SPEC 本来就没有完成的 run，继续停留 `implementing` 只会卡死调度。回退后，`full_scan` 自动发现这些 SPEC 并重新派发。停留 `drafted` 的存量 SPEC 也会在 `full_scan` 时被自动晋升（前提是 `promote_mode` 为 `auto`）。

#### 恢复闭环复查

`core/pm_engine/recovery.py` 的 `RecoveryWatch` 组件为每次自动恢复注册观察项，在可配置的复查间隔后复查该 SPEC 是否真实恢复推进。观察项持久化到 `.fenix/recovery_watch.json`，daemon 重启后续查。如果复查发现 SPEC 仍然停滞（同一指纹的信号在冷却期外再次出现），则上报 `dispatch_stalled` 信号。这个机制防住的是「自动恢复成功但 SPEC 实际卡在别的地方」的静默故障：恢复不是终点，恢复后的推进才是。

#### Run sweeper：清理悬空 run

`core/event_bus.py` 的运行期扫除器定期检查 `.fenix/runs/` 目录中的 run 状态：如果一个 run 的进程已退出但状态字段仍显示「运行中」，sweeper 把它标记为超时终止，释放调度锁。这防止了 Agent 进程崩溃后残留的 run 状态卡死整个调度循环。

#### Worktree 遗产清理与 autostash 回收

`core/worktree_manager.py` 管理实现 run 的 worktree 生命周期。每个 worktree 在创建时登记到活动集，run 结束后进入遗留宽限期，宽限期内 worktree 保留供参考，超时后由 sweeper 回收。派发前的 autostash（`fix-autostash-orphans` 机制）在主树有未暂存修改时自动 `git stash`，确保 worktree 创建和分支操作的原子性。滞留的 autostash 条目由 `reclaim_stale_autostash()` 定期兜底回收：先合并到主树（`stash → merge → pop`）；pop 发生冲突时按**三分诊**逐文件处置，绝不静默丢弃——态 1 对每个 UU 冲突文件做 `git merge-file` 三方重试（两侧改动都保留，失败即进下一态）；态 2 逐文件 `git checkout --theirs` 取回 stash 版内容落工作区，再 `commit --only` 只把本次冲突路径入库留审计；态 3 兜底把 stash 版内容至少落工作区并登记 disposition。stash 条目一律保留记账（不自动 drop，可经 `git show <sha>:<file>` 找回）；三分诊后复查仍有 UU 残留时主树保持半合并状态，交人工处置。`reclaim_stale_autostash_if_idle()` 只在调度器空闲时触发，不与正常派发竞争。

#### stash pop 冲突三分诊

autostash 条目的 `git stash pop` 也可能撞上冲突。`core/worktree_manager/stash_guard.py` 按现场把冲突分三类处置，全程**不丢弃任何 stash 条目**：

1. **态 1 · 三方重试**：用 stash 父提交、恢复时刻 HEAD 与 stash 内容做三方 merge-file 合并，能干净合出即直接恢复；
2. **态 2 · 恢复 commit 只入库冲突路径**：`checkout --theirs` 取 stash 侧内容，`git add` 后以 `commit --only` 仅提交冲突路径，把处置留成可审计的提交；
3. **态 3 · 兜底落工作区**：至少把 stash 内容完整落回工作区并登记处置记录（disposition）——绝不执行 `checkout -f HEAD` 之类的静默丢弃。

三方合并失败本身不是异常（返回失败标记交上层分类）；条目一律保留到确认恢复成功，回收器只兜底滞留项。

#### merge-back 的 spec 目录在飞守卫

merge-back（把实现分支合并回主树）开跑前有一道前置检查（`core/worktree_manager/mergeback.py`，位于 rehearse 与 wip 重叠闸之后、clean tree 检查之前）：若 `spec/changes/<spec>/` 目录在主树存在未提交编辑（含未跟踪文件），说明有别的会话正在改这份 SPEC 的任务书/设计文档——此时合并会把「文档改动」与「代码改动」搅进同一提交。守卫的处理是**有界顺延**：默认 60 秒 / 轮、至多 3 轮（总计约 3 分钟，`mergeback.spec_dir_inflight_retry_delay_seconds` / `spec_dir_inflight_max_rounds` 可调；STATE 字段 `_merge_retry_pending` 记账），期间不重派实现轮、不消耗预算；顺延超限回落人工通道（merge 熔断告警）。守卫解析自身失败时 fail-open 放行，不因守卫故障阻塞正常合并。

#### 重启协议

daemon 由 `fenixd_supervisor.py` 托管的完整重启协议是自愈链路的最后一环：daemon 进程崩溃时 supervisor 自动拉起，启动后执行 boot recovery，将中断状态的 SPEC 回退 `ready`、续查恢复观察项、启动 sweeper。项目的启停通过 `/fenix-dashboard` 或 `/fenix-setup` 操作，跨项目的统一管理由 `/fenix-dashboard` 负责。这个协议保证了 daemon 异常退出不会导致整个系统停摆。

**唯一托管启动路径与托管态**：daemon 的唯一合法启动路径是经 supervisor 托管——`/fenix-setup` 第 7 步与 Dashboard 项目页「启动」均以 systemd unit `fenixd-<项目名>-<哈希>.service` 拉起 `fenixd_supervisor.py --project-root <根>`（unit 缺失时自动生成安装并 `enable --now`），承载载体为 systemd（`Restart=on-failure` 崩溃自动拉回、`SuccessExitStatus=75` 熔断/放弃看护不被拉回、开机自启），daemon 是 supervisor 的子进程，systemd 监督对象是 supervisor 不是 daemon。停止语义为「写 `.fenix/stop` → SIGTERM daemon → supervisor 收口退出」。daemon 运行状态分三态：`managed`（受托管）、`unmanaged`（裸 daemon——进程在跑但无 supervisor，restart_request 无人消费，需经 Dashboard「安装托管」或 `/fenix-setup` 恢复）、`stopped`（未运行）。daemon 启动自检在托管缺失时落 `supervisor_missing` 告警并升级人工。

#### 代码陈旧自愈与启动失败熔断

daemon 进程持有的是启动时刻的代码副本（Python import 后不重载磁盘文件），在自我开发场景下「代码陈旧」是常态而非异常。陈旧检测（`fenixd.py` 每 30s 检测点比对 `fenixd.py` + `core/**/*.py` mtime 与启动 baseline）是持续状态而非一次性事件：命中后保持 `self._code_stale` 为真、落一条 `signal_type: stale_code`、`severity: warning` 的 escalation 告警，直到重启刷新 baseline 或磁盘代码回退才解除。该告警为 `warning` 级——陈旧属可经空闲自愈收敛的持续状态，无需人工介入，故写入即自动标记已处理：**不进**人工告警横幅与待处理队列，仅在运维记录页/历史区可见；告警写入由状态边沿（假→真）触发，单个陈旧周期内不重复堆积。

陈旧自愈的触发条件是**同时**满足：陈旧为真、`stale_code_selfheal.enabled` 为真（缺省开启）、项目受 supervisor 托管（`managed`）、`.fenix/restart_request` 不在册。空闲判定口径是**同时**满足三源皆空：（1）`pm_engine._active_runs` 无活跃 run（planner / implementer / verifier / judge 全部形态均在其内）；（2）`agent_runner._running_agents` 无在飞 agent run——spec-review 评审 run 不占 `pm_engine._active_runs`（`_active_reviews` 独立登记），只在 `_running_agents` 内可见，缺这一维则重启会在评审中途杀掉在飞评审 run（`evo-stale-selfheal-restart-cooldown` 2.1 补全）；（3）admin 处置 worker 池无在途任务（worker 池未启用时该维度视为空闲）。任一非零即判非空闲，倒逼计时清零。连续空闲达到 `stale_code_selfheal.idle_confirm_seconds`（缺省 600s）后 daemon touch `.fenix/restart_request`，supervisor 执行的仍是既有优雅重启协议（restart_request 协议本身不变）。未托管项目（`unmanaged`）不自愈——`restart_request` 无人消费，写了即死信，此时仅维持陈旧告警，交由 Dashboard「安装托管」或 `/fenix-setup` 的安装托管路径处置。

自动重启会把新代码引入运行中的系统：若新代码无法启动，supervisor 的启动失败熔断兜底——daemon 启动后 60 秒内退出计为一次启动失败，连续 3 次失败时停止自动拉起，写熔断标记 `.fenix/supervisor_fused`（独立文件，含时间戳/失败次数/自身 pid，便于手工删除），在 `supervisor.log` 落 critical 记录并经既有告警通道产出 `severity: critical` 的 `supervisor_fused` 告警。人工恢复路径：修复代码 → 删除 `.fenix/supervisor_fused` → 重启 supervisor；或直接重启 supervisor 进程（计数与熔断不被新进程继承）。daemon 存活超过 60 秒重置连续失败计数为 0，容忍偶发的单次启动抖动。配置关停（`stale_code_selfheal.enabled: false`）是另一个退出通道：此时陈旧状态与告警仍产生（正确的长期提醒，因为陈旧确实是持续缺陷），只是不再自动触发重启。

**重启冷却与自触发识别**（`evo-stale-selfheal-restart-cooldown`）：自愈重启本身也可能形成正反馈——「重启 → 新进程很快又判陈旧 → 再重启」在 47 分钟内触发过 27 次重启（2026-09-20 事故），杀掉在飞评审 run 并造成大量无意义全量扫描。因此每次自愈重启都向 `.fenix/restart_history.jsonl` 追加一条 `{"ts", "self_triggered", "self_triggered_streak"}`（超过 24 小时的条目在检测点清理；文件缺失/行损坏按空或该条忽略，不阻断自愈），触发前依次施加两道闸：

- **冷却**：`cooldown_window_seconds`（缺省 1800s）窗口内自愈重启次数 ≥ `cooldown_threshold`（缺省 3），**或**冷却锁存未到期（自首次进入冷却起 `cooldown_duration_seconds`，缺省 600s）→ 跳过触发并清零 idle 计时。锁存是「冷却持续 10 分钟」的落地点：只有窗口计数会因条目老化提前回落，锁存确保冷却期满前不再触发。首次进入冷却（状态边沿）落一条 `signal_type: stale_selfheal_cooldown`、`severity: warning` 的 escalation 告警（1s 粒度 tick 不重复堆积）；冷却期间陈旧告警仍保持显示，只是不再触发重启。
- **自触发识别**：距上次自愈重启不足 `self_triggered_window_seconds`（缺省 300s）又检测到陈旧再现 → 判为自触发型陈旧，只记一条 WARNING、**不写** `restart_request`（此刻重启只会延长循环），本周期标记为自触发，窗口过期后由后续周期照常收尾（同一段连续空闲即触发，不再额外重算）。连续自触发次数以「重启周期」为单位持久化累计：窗口内延续的重启 streak + 1，距上条 ≥ 窗口的过期重启使 streak 归零（循环已断）；streak 达 `self_triggered_threshold`（缺省 3）的那一次升 `signal_type: stale_selfheal_loop`、`severity: critical` 告警，交人工判断是否为 evo run / 代码更新形成的循环。计数只放进程内存则阈值恒不可达（每次自触发都伴随一次重启、新进程归零），故必须持久化。

两机制**无独立开关**：整体关闭即 `stale_code_selfheal.enabled: false`（向后兼容，缺省行为不变）。五个新键经 `.fenix/config.yaml` 配置 + 30s 热更新生效（缺省 1800 / 3 / 600 / 300 / 3，非正整数回退缺省，`0` 不等效关闭），Dashboard 面板未暴露，详见[配置参考](../reference/09-config.md#stale_code_selfheal代码陈旧自愈)。

**悬空超时硬上限**：陈旧自愈在「非空闲」时会一直等；但若陈旧为真却始终等不到空闲窗口（悬空）超过 `stale_code_selfheal.max_dangling_seconds`（缺省 14400 秒 = 4 小时，`0` = 关闭，`fenixd.py`），就不再等全空闲，而是直接走规划性重启。超时触发时落 `stale_code_dangling_timeout` 告警（warning 级，进人工待处理视图，60 分钟去重），提示「自愈被长期非空闲状态压制，已强制重启」。

### 告警系统：自愈无法覆盖时升级人工

前四类机制覆盖了大多数异常，但有些情况无法自动化处理：merge 冲突的根因是 git 历史分歧、SPEC 卡在 `blocked` 状态且自动恢复无效、同一 SPEC 反复失败但每次失败原因不同。这些场景需要人工介入，告警系统就是把框架无法解决的问题升级给人的通道。

#### 告警检测

`core/admin_monitor.py` 的 `AdminMonitor` 在每个调度周期执行一次巡检（间隔可配置），检测多类困境信号：`repeated_failures`（同一 SPEC 连续失败）、`flapping`（状态机空转回路 `ready↔implementing`）、`stuck`（run 卡死停滞）、`merge_streak`（合并反复失败）、`blocked_stuck`（`blocked` 滞留）、`daemon_errors`（守护进程异常）、`family_explosion`（fix 族爆炸），以及 `dispatch_stalled`（派发停滞）等。每个信号都有独立的检测逻辑和判定阈值，检测结果通过 `_handle_signal()` 进入处置流程。

#### 分级流向与冷却

困境信号按严重度分流：`critical` 和 `major` 级别的信号唤起 Administrator（`_invoke_administrator()`），`minor` 和 `auto-resolve` 级别走自动解决。Administrator 的唤起有冷却期：同一信号在冷却期内只记日志不重复唤起，防止反复触发导致的告警风暴。冷却期的配置键是 `admin.escalation_cooldown_minutes`，具体默认值参见[调度治理规则](#告警分级流向)。

#### 告警生命周期闭环

`core/alert_lifecycle.py` 解决的是告警与 spec 状态脱钩的问题：升级告警产生后，spec 的后续状态变化（恢复、验证通过、到达终态）不会自动回写告警，导致管理员视图被历史噪音淹没。模块提供纯函数判定逻辑：关联 spec 状态到达终态（`done`/`pushed`）或离开 `blocked` 即视为条件解除，告警被标记为已自动闭环。结构化触发条件（`trigger` 字段）在告警写入时埋点（`build_trigger()` + `attach_trigger()`），使闭环判定有明确的依据而非猜测。无 `trigger` 字段的存量告警按 `signal_type` 推断 condition 做存量回填。

`_send_human_escalation_alert()` 和 `_escalate_env_blocked()` 分别处理常规升级告警和环境阻塞告警：前者在 Dashboard 红色横幅展示，后者在 SPEC 详情页标记 `blocked-env` 状态。两种告警最终都写入 `admin_alerts.json`，运维记录页统一展示，每条告警带信号类型、严重度、证据与处置建议。

#### 信号前置探测与处置回写

请求型困境信号（`verify_regression_missing` / `verify_contract_missing` / `build_artifact_paths_missing`）在摄取时先做一次**只读前置探测**（`core/admin_monitor.py`）：诉求若已满足（比如 verify.yaml 其实已补上），直接标记 handled + resolved 留痕，不再唤起 Administrator——admin 会话是贵的，能不叫就不叫。反之唤起后，admin 处置到达终态时结果回写信号（`handled=true`），人工触发与豁免路径同样留痕，形成「信号 → 处置 → 回写」闭环。

#### 告警降噪治理

`daemon_errors` 类告警有指纹级降噪（`core/admin_monitor.py`）：daemon 重启后的首次扫描对既有指纹冷却 30 分钟（`DAEMON_ERROR_RESTART_COOLDOWN_MINUTES`），避免「每次重启都把陈年错误重新喊一遍」；同一指纹的孪生条目合并计数。两类项目级抑制：fixture 项目（dashboard.yaml `fixture: true`）的错误不产生告警；「SPEC 已交付但声明内容缺失」以 `spec_delivered_no_content` 独立信号承载（替代旧的 spec_content_missing，**不冻结** SPEC，见 `core/pm_engine/spec_integrity.py`）——交付后的产物漂移是提醒，不是事故。

### 机制衔接：纵深防御的完整链条

回顾五类机制的衔接：声明 lint 在 SPEC 撰写阶段拦截格式与路径错误（零成本拦截，不消耗 Agent run）；门禁在状态转换和报告校验时做结构化硬校验（只信数据结构，不信 LLM 判断）；运行时守卫在 Agent 执行期间拦截越权操作（worktree 隔离 + 图片读取禁止 + 场景分批）；自愈链路在异常中断后自动恢复到可调度状态（boot recovery + 恢复复查 + sweeper + autostash 回收）；告警系统在自愈无法覆盖时升级人工。每一层都为下一层兜底，每一层的失效模式都被下一层覆盖。需要了解具体阈值与运维参数时，参见[调度与治理规则](#调度治理规则)；需要了解配置项的完整清单，参见[配置参考](../reference/09-config.md)。

## 调度治理规则

Fenix daemon 自动调度 SPEC 时受一组预算、重试与熔断规则约束，目的是防止三类失控：无限烧钱、无限重试、状态空转。理解这些规则之后，SPEC 卡住时你就能判断是哪条规则在起作用，以及该动哪个配置键。

上一节回答「框架靠什么机制保证不出事」（目的/原理/控制点），本节给出这些机制背后的数值口径：预算多少、退避几秒、告警几级流向谁。第一节先交代**调度节拍**——SPEC 靠哪些事件源被唤醒、兜底扫描为什么是 30 分钟——后面各节讨论的预算、退避与熔断，都作用在这套节拍之上。

### 实现者任务书完成度硬门

实现者（implementer）与快速通道（fast-track）的 run 在进程 exit 0 之外，还必须通过**结果产物硬门**（`_check_agent_result_artifact` 的 implementer/fast-track 分支）才会被标记 succeeded。校验对象是**本轮 run 的 worktree 根目录**下的 `.fenix-run-result.json`（不读主树拷回副本——主树共享文件跨 spec，读它会把上一轮/其它 spec 残留与本轮产物混为一谈）。

**硬门判据**（依次校验，任一不满足 → 抛 `AgentArtifactGateError`，run 不计 succeeded）：

1. **存在性**：文件存在、非空、合法 JSON、顶层为对象；
2. **status 白名单**：顶层 `status` ∈ `{"success", "error", "partial"}`（白名单外取值如 planner 词汇一律判失败）；
3. **success 完成度**：`tasks.md` 无未勾选数字任务（口径与 verified→done 门禁 `_task_completion_blocker` **同源**，`^- \[(x| )\] (\d+\.\d+)`），且结果文件顶层 `completed_tasks` 数组与已勾选 id 集合**完全相等**（缺项/多项/含非数字 id 判失败）；
4. **partial 申报一致性**：`completed_tasks` == 已勾选集合、`unfinished` == 未勾选集合、两集合互斥且并集 == 全部数字任务 id（防止 partial 成为绕过 success 判据的缺口）；
5. **能力探测下的 TaskUpdate 核对**（条件化）：仅当本轮 run 的 `init.tools` 含 `TaskCreate` 时，额外强制 `done_ids` 覆盖全部已勾选 id；不含（或 init 事件不可得）时**跳过**该项并写入 `impl-task-crosscheck-skipped` 审计事件——无条件强制会让硬门在 Task 家族工具不可用的派发路由上永远无法通过，形成「拒绝 → resume → 再拒绝」的预算烧穿循环。

`status == "error"` 时不施加任何完成度类判据（agent 自报失败即按失败处理）。

**失败处置 = 原地续做而非废轮**：硬门失败复用 `AgentArtifactGateError` 既有通道——保留 worktree 与 run 现场、按既有退避序列原地重试、以同一 worktree 与 `--resume` 会话续做，MUST NOT 清理 worktree、MUST NOT 把该轮判为「零成果需整轮重做」。续做轮 prompt 注入硬门归因（缺口任务 id 清单与失败类别），agent 无需重新推导剩余范围。连续失败由既有 provider-transient 退避与实现尝试预算机制收口（不新增独立重试计数）。

**partial 诚实上报语义**：实现者做不完时 MUST 以 `status: "partial"` 收工并如实登记 `unfinished` 数组，MUST NOT 用 success 掩盖未完成项。`partial` 是**非成功**终态：不进 `implemented`、走失败/重派通道并**消耗实现尝试预算**（不得走硬门失败的不消耗预算续做通道，否则形成「申报 partial → 无限续做」的预算绕行）；连续 partial 由既有预算上限收口并转 blocked 交人工。partial 轮之后 `verified → done` 门禁 fail-closed 拦截（不会带未完成任务推进 done）。

**残余风险（如实说明）**：`completed_tasks` 与 `tasks.md` 的集合相等校验只能保证「申报自洽」（agent 说做完了、勾选与申报一致、任务书已勾齐），**抓不住蓄意「先勾后做」**（先勾选再假收工）。在过程性工具（TaskUpdate）不可用的路由上，框架能观测到的只有「文件改了、提交了、自报做完了」。本硬门至少把**显式空跑**（agent 主动收工自报 success 却留 17 项未勾）从「可发生」变成「不可能」；真正的防线是验证场景覆盖任务面（另行评估）。


### 调度节拍：SPEC 何时被唤醒

在讨论预算与退避之前，先回答一个更前置的问题：**一个 SPEC 什么时候会被唤醒去派发？** 答案不是单一轮询，而是「事件驱动为主 + 多层定时兜底」。

#### 唤醒源全景

| 唤醒源 | 间隔 / 时机 | 做什么 |
|--------|------------|--------|
| **文件监听器** | 2 秒（比对 STATE.md 校验和） | 状态一变即为该 SPEC 产出事件并派发——**正常路径** |
| **定时拾取** | 60 秒 | 检查 `start_after` 已到期的 SPEC 并派发（哨兵 `manual` 的 SPEC 永不参与到期检测） |
| **恢复闭环复查** | 60 秒 | 复查到期的恢复观察项（见下方盲区） |
| **配置热更新** | 30 秒 | 配置文件 mtime 变更即原地重载 |
| **自动归档检查** | 300 秒 | 终态 SPEC 超阈值则归档 |
| **孤儿清理** | 600 秒 | 回收残留 worktree / autostash |
| **全量扫描 `full_scan`** | `schedule.poll_interval_minutes`（默认 30 分钟），另在 daemon 启动与 STATE.md 变化时触发 | **兜底**：捞监听器漏掉的事件与「没有事件源」的孤儿态 |

`full_scan` 依次做三件事：比对全部 SPEC 的状态变化并派发事件、逐条执行恢复动作（孤儿 ready 白名单重派、中断态回退）、跑阻塞检测（`check_blockers`，内含恢复闭环复查）；每轮开始前还会先跑一次悬空 run 清扫。

上表中前六项与最后一项性质不同：前六项是**精确定向**的（谁变了就处理谁），全量扫描是**无差别兜底**的——这也决定了它的间隔取值。

#### 为什么兜底扫描是 30 分钟：不是成本问题

实测（192 个 SPEC 的仓库，137 次 `full_scan`）：**中位 26.7 毫秒**，其中 100 次低于 100 毫秒；仅有两次超过 5 秒，且都不是扫描自身开销——一次计时窗口内套了一次远端 `git push`（网络 IO），一次是 daemon 启动的冷路径。按 30 分钟一次计算，占空比约 **0.0015%**。

所以这个间隔**不是被成本压出来的**，而是在「兜底及时性」与「恢复动作的副作用放大半径」之间取的保守值：`full_scan` 的恢复段会重新评估每个 SPEC 并可能重新派发，一旦恢复判据有缺陷，缩短间隔会成比例放大后果（`add-spec-status-modal-budget` 曾有每小时重验 9 轮的实证）。

**结论：要缩短等待，应当补事件源，而不是提高扫描频率。**

#### 已知盲区：两类 SPEC 没有「能唤醒自己」的事件源

上面所有唤醒源有一个共同前提——**变化发生在该 SPEC 自己身上**（自己的状态变了、自己的定时到了、自己的观察项到期了）。有两类等待不满足这个前提，只能等下一轮全量扫描（最坏一个扫描周期）：

1. **依赖满足型**：SPEC A 声明 `depends_on: B`，A 因依赖不满足被跳过并出队；之后 B 转入接受态（`done`/`pushed`/`implemented`/`verified`）——那是 **B** 的状态变化，不会为 A 产出任何事件。
2. **恢复观察项通过型**：观察项到期复查时，若判定「已恢复推进」则只关闭观察项、不派发；若判据把「登记时 implementing、窗口内回退 ready」误判为已推进，该 SPEC 就静默滞留 `ready`。

两类盲区在 2026-09-12 均实测到（分别空等 25 分钟与 6 分钟，期间并发槽位是空闲的）。该盲区由 `fix-dispatch-wakeup-gap` 处置（依赖定向唤醒 + 复查通过即派发）。**在它落地前，若观察到 SPEC 长时间停在 `ready` 而槽位空闲，先确认是否落在盲区，而不是误判为槽位或预算问题**——查 `.fenix/logs/fenixd.log` 中是否只有 `Skipping '<spec>': dependencies not satisfied` 或 `Recovery watch passed`、且此后长时间无该 SPEC 的派发记录。

#### 相关参数

| 参数 | 默认值 | 作用 |
|------|--------|------|
| `schedule.poll_interval_minutes` | 30 | 兜底全量扫描间隔（热更新） |
| `pm.recovery.followup_check_minutes` | 15 | auto-recovery 后的闭环复查窗口 |
| `pm.recovery.ready_stall_threshold_minutes` | 20 | 假就绪滞留判定阈值 |
| `agents.max_concurrent` | 5 | 同时在飞的 Agent run 并发上限（见下节） |

文件监听 2 秒、定时拾取 / 恢复复查 60 秒、归档 300 秒、孤儿清理 600 秒均为代码常量，不可配置。


### 优先级与并发

调度采用**宽松优先级并行**策略：任务 X 可派发当且仅当没有比 X 更重要的活动任务（即 `min(active_priorities) >= X`）。同一优先级内的任务可并行至 `agents.max_concurrent` 上限；不同优先级也可并发——只要有空闲槽位且没有更重要的活动任务，低优先级 SPEC 无须等所有高优先级 SPEC 完成。已在运行的任务不会被新到的高优先级抢占（不抢占）。

派发队列支持老化：条目等待越久，参与比较的优先级档位（effective 档位 = base − 老化收益）逐步放宽，给被高优任务持续占用挡住的低优任务打开派发窗口。活动任务不参与老化——派发后活动集合记录 base 原值；同级（effective 相等）条目保持先入队先派发的队首顺序（FCFS）；老化仅内存态，daemon 重启重建队列即从零计时。

优先级在 Dashboard 与 `/fenix-status` 中可见，也可以在 Dashboard 的 SPEC 详情行直接调整。


### 三类预算

| 预算 | 配置键 | 行为 | 耗尽后果 |
|------|--------|------|---------|
| **实现尝试预算** | `agents.impl_run_budget` | 每 spec 跨修复周期的实现 run 启动次数上限（含首次实现与每轮修复、含单次派发重试 attempt） | `blocked` + 人工告警，不再自动重派 |
| **Token 预算** | `agents.token_budget_millions` | 单 spec 累计 input token 预算（单位百万）；累计到 80% 发提醒告警、100% 发升级告警 | 不自动冻结，告警由人工决定处置 |
| **每日运行上限** | `agents.daily_run_limit` | 每日全部 Agent 运行总数上限（0=无限） | 当日停止派发 |

> 另有一类**不消耗预算的豁免**：判定为基础设施（infra）问题的验证失败轮不计入验证失败冻结判定，对应验证 run 的预算幂等退款——详见[验证体系](05-verification.md)的「infra 失败预算豁免」。


### 重试、退避与秒挂冷却

失败重试由 `agents.max_retries` 控制，设定失败 Agent run 的最大重试次数。

派发锁冲突按 `pm.dispatch_backoff_schedule`（默认 `[30, 120, 600]` 秒）递增退避：派发 implementer 遇到 worktree already active 时依次拉长等待间隔，期间不消耗 attempt 配额；若序列耗尽仍拿不到锁，触发 `dispatch_stalled` 信号升级处置。

秒挂冷却针对「刚启动即失败」的 run：这类 run 会进入冷却期，冷却期内 implementer/fast-track/planner-plan/verifier 的再次派发一律跳过（repair 车道不经队列，由 repair_lane 在派发前直查同一冷却），防止失败—重派—再失败的反抖空转。

**信号死法冷却**：同一 SPEC 连续 3 次以「信号死亡」收场（进程被 Exit 143 / 负信号杀死，且非人工关停、非框架主动终止）时，进入 600 秒冷却——期间全部 agent 类型的重派一律跳过、不消耗任何预算，到期自动恢复，并落 major 告警（15 分钟节流，`core/agent_runner/provider_circuit.py`、`core/pm_engine/dispatch/queue.py`）。与秒挂冷却同时命中时取更晚到期者。


### 瞬断熔断与解封渐进恢复

provider（LLM 路由）持续报错会触发熔断；熔断的解除不是瞬间完成的，而是一套渐进恢复态序（`core/agent_runner/provider_circuit.py`）：

**冻结 > post-unseal hold > 探针观察窗 > 错峰放行 > open**

1. **post-unseal hold**：解封后先按 `agents.transient_unseal_backoff_base_seconds`（缺省 60 秒）× 解封次数退避等待，封顶 `agents.transient_unseal_backoff_max_seconds`（缺省 600 秒）；
2. **探针观察窗**：只放一条最高优先级探针，窗口 `agents.transient_unseal_probe_window_seconds`（缺省 120 秒）内同指纹新故障记账即判探针失败；
3. **错峰放行**：探针通过后按 `agents.transient_unseal_release_stagger_seconds`（缺省 30 秒）节拍逐个放行积压派发，避免惊群；
4. **open**：稳定窗 `agents.transient_unseal_stable_window_seconds`（缺省 1800 秒）内无新故障，解封次数随之衰减。

`backoff_base_seconds` 置 0 可整体禁用该解封节奏（解封到期即全量放行，不进 hold / 探针 / 错峰）；`release_stagger_seconds` 置 0 仅取消错峰节拍——hold 与探针观察窗仍在，放行不再按节拍逐个进行。重新熔断时上述中间态全部作废、从头再来。

**排查入口**：SPEC 停在 `ready` 却迟迟不派发、并发槽位空闲时，先查 `.fenix/logs/fenixd.log` 的解封保持日志（特征串 `Transient unseal ... active — N queued dispatch(es) held`）——你遇到的可能不是调度或预算问题，而是某条 provider 车道还在 hold / 观察窗 / 错峰放行中。


### 超时活性监督

`agents.timeout_supervision` 默认启用。run 到达 `run_timeout_seconds` 后并不直接 kill，而是先按一组规则判定：

1. 总墙钟 ≥ `absolute_max_seconds` → 无条件终止
2. 已续期 `max_extensions` 次 → 终止
3. `judge_window` 秒内零 run 事件 → 跳过 LLM 直接判停滞终止
4. LLM 判定 advancing → `deadline += extension_seconds` 续期；stagnant / judge 不可用 → 终止留证

对用户的实际含义是：run 超过超时时间后可能仍在续期运行，Dashboard 显示「运行中」不代表卡死；真正停滞的 run 会被终止并留下证据。


### run 止损（run-stall budget）

超时活性监督回答「run 超时后要不要续期」；run 止损补上另一面：**没到超时、但持续低效空转的 run 要不要提前止损**。三件套语义（`core/agent_runner/runner.py`、`core/config.py`）：

1. **取消旗标跨 attempt 生效**：run 被取消后，同一槽位的原地重试不会把它复活——未在飞的 run 登记取消同样生效；
2. **原地重试让位**：并行出题的半成品已被隔离（discarded 标记）时，重试 run 检测到即主动让位退出（日志特征 `[retry-yielded]`），不覆盖新一轮产物；
3. **停滞复合判停**（任一命中）：观测窗内连续多次出现 ≥120 秒的慢往返（`RUN_STALL_ROUND_SECONDS=120`，最少 2 次采样、占比过半触发）；或停滞占比过半且超过窗口分钟数无产物文件 mtime 进展。命中即：写 WIP checkpoint → 终止 run → error 终态带 `[run-stall-budget]` 前缀。

| 配置键 | 默认值 | 作用 |
|--------|--------|------|
| `agents.run_stall_budget_enabled` | `false` | 总开关（缺省关闭，热更新生效） |
| `agents.run_stall_budget_stalls` | `5` | 观测窗内允许的停滞次数 |
| `agents.run_stall_budget_window_minutes` | `10` | 观测窗长度（分钟） |

与超时活性监督的关系：监督是「到期审、LLM 判 advancing 可续期」；止损开启后，停滞 run 在观测窗内即被主动终止，而不是靠续期无限拖延。


### 草稿人工放行

默认情况下，SPEC 注册为 drafted 后由 PM Engine 自动晋升 ready 并立即调度实现。对于重要改动，你可以把草稿晋升切为人工审批，让 SPEC 停留在草稿态供人工阅读，确认无误后再放行。

**配置开关**：`gates.promote_mode`（默认 `auto`，热更新生效，设置页「审批」页签可调；值语义与 `gates.approve_mode` 一致）
- `auto`（默认）：SPEC 注册后自动晋升 ready 并调度（现状不变）
- `manual`：SPEC 停留 drafted，不晋升、不派发、不写 error（设计行为而非故障）

**放行方式**：

1. **Dashboard 项目页**：对 drafted 状态的 SPEC，点击「晋升 ready」菜单项，确认后执行晋升（软化+lint+transition）
2. **CLI 命令**：`python3 bin/fenix_cli.py promote <spec> [--project <path>]`（缺省当前目录）
3. **/fenix-ready skill**：在 Claude Code 会话中执行 `/fenix-ready <spec>`，先阅读草稿再放行

**Lint 拦截**：晋升时仍执行完整 lint（声明形态+tasks 可解析性），违规时 SPEC 停留 drafted 并在 STATE 写入错误明细，可在 Dashboard 或 CLI 反馈中查看。修正后重新晋升。

**闸口切回后的存量处理**：把 `promote_mode` 从 `manual` 改回 `auto` 后，下一次 full_scan recovery 会自动晋升停留 drafted 的存量 SPEC，无需逐个手动操作。


### SPEC 手工激活（待激活）

定时拾取（`start_after` ISO8601）能表达「某个绝对时间点之后拾取」，但缺少「永不到期、等人发话才拾取」这一档。`start_after` 取值域扩展出第三个哨兵值 `manual`（add-spec-manual-activation）：

- **语义**：`start_after: manual` 的 SPEC **永不到期**，不会被调度器拾取，须人工激活后方可进入调度。它与定时拾取、冻结同属「有意等待」语义——不写 error、不翻状态、不触发告警巡检。
- **拦不拦晋升取决于 `gates.start_after_scope`**：手工激活的「拦截」以**实现派发口**为界恒成立；晋升/评审入口是否同样被按住由 `gates.start_after_scope` 决定（见[配置参考](../reference/09-config.md#gates)）：
  - `dispatch`（默认）：只拦实现派发——`manual` 哨兵照常晋升（含 `promote_mode` 语义）并（按评审判定）起评审，评审通过后停在 `ready`，不派发实现直到人工激活；
  - `full`：同时按住晋升与评审——`manual` 哨兵停留 `drafted`，晋升与评审一并等到人工激活。
  - 两种档位下**哨兵「不自动实现」的保证恒成立**：实现派发口的 `start_after` 门无条件，`ready + manual` 恒不派发。
- **与非目标区分**：`depends_on` 的调度语义不变（仅列表展示依赖标记）。

**激活入口清单**：

| 入口 | 操作 |
|------|------|
| Dashboard「修改状态」弹窗 | 调度小节「激活（立即调度）」按钮（双向：亦可「设为待激活」） |
| CLI | `python3 bin/fenix_cli.py activate <spec> [--project <path>]` |
| `/fenix-new` | §1.6 执行时机第三档「手工激活」（注册时写 `start_after: "manual"`） |
| evo 同意立项 | 「同意立项」弹窗执行时刻三档中的「手工激活」 |
| `/fenix-ready` | 放行时可选手工激活（仓库外 `~/.claude/skills/fenix-ready`，人工同步，见下） |

**人工步骤（仓库外，非本仓库交付物）**：`/fenix-ready` skill 位于 `~/.claude/skills/fenix-ready/`（仓库外独立目录），其「放行后立即调度 / 设为待激活」选项须由人工在主树手工补做（改动要点：放行确认处增一问「放行后立即调度，还是设为待激活？」；选待激活时把 SPEC 的 `start_after` 写为 `manual`）。

激活动作 = 把 `start_after` 由 `manual` 置为 `null` 并即时唤醒派发（复用 scheduling kick 文件信号），daemon 主循环 1s 粒度拾取即派发。

**信号载体（fix-scheduling-kick-single-slot）**：scheduling kick 信号载体为**每 SPEC 一文件**的目录形态 `.fenix/scheduling_kick/<spec>.json`（内容 `{"spec", "action": "clear-start-after", "created"}`）。同一 SPEC 重复清空幂等覆盖自身文件；**不同 SPEC 互不阻塞**——不再存在单槽位冲突导致第二个唤醒信号被静默丢弃。旧单文件路径 `.fenix/scheduling_kick_request.json` 由消费侧只读兼容（存量项目一次性迁移，消费后删除，新写入一律走目录）。

**诚实回报语义**：清空定时 / 激活动作的成功响应（API 200 / CLI exit 0）只代表 `start_after` 已成功置 null；若即时唤醒信号写出失败，响应携带 `warning`（「已清除定时/已激活，但即时唤醒信号写入失败，将由下次扫描（缺省 ≤30 分钟，即 `schedule.poll_interval_minutes`）派发」），前端与 CLI 依此分支文案，MUST NOT 无条件宣称「立即恢复调度」。

**陈旧信号回收（代码常量 1 小时，不可配置）**：daemon 启动清扫与周期计时段（600s 孤儿清扫节拍）对信号目录对账——`created` 在回收阈值内的条目先消费再删（唤醒幂等）；早于阈值 / `created` 缺失 / 损坏的条目仅删除不唤起（防 daemon 长期停机后残留信号在恢复时引发一轮病态集中派发）。旧单文件路径同受该阈值约束。该阈值与文件监听 2 秒、定时拾取 / 恢复复查 60 秒等均为代码常量，不可配置。


### SPEC 方案评审门禁

在草稿晋升链（软化 + lint）之后、进入 `ready` 之前，还有一道**方案级评审**：由一个独立的 `spec-review` Agent 阅读 SPEC 的 proposal.md、design.md 与 tasks.md，对方案的**目的适配性（goal-fit）**、**漏洞（hole）**、**回归风险（regression）** 三个维度做单轮只读判断，把方向性风险挡在实现之前。机械 lint 只管「声明路径长什么样」，方案评审管「这条路走不走得通」。

**评审触发条件**：默认（`gates.spec_review_mode: auto`）全部 SPEC 在草稿晋升时进入评审；仅当**四项全部命中**时才跳过评审直通 `ready`：

1. `mode == fast-track`（.spec.yaml 执行模式）
2. 能力目录数 ≤ 1
3. 交付物声明条目数 ≤ 3
4. **名称非 `evo-` 前缀**

`evo-` 前缀是**硬否决项**：自进化批量产出的 SPEC 即使同时满足前三项也必须评审（无人工方案背书，是本特性最主要的目标受众）。字段缺失（无 `mode`、无声明段）时保守取「不跳过」——判据判错时偏向多评审而非漏审。`gates.spec_review_mode: never` 时跳过全部评审（整体逃生门，见[配置参考](../reference/09-config.md#gates))。

`start_after` 未到期的 SPEC 是否进入评审由 `gates.start_after_scope` 决定：`dispatch`（默认）档下定时/待激活 SPEC 照常进入评审（提前拿到评审结论，实现等到期）；`full` 档下停留 `drafted`，到期/激活才晋升并评审（见[配置参考](../reference/09-config.md#gates)）。

**三种评审结论**：

- `approved`（方案可行且无改动）→ `ready`
- `repaired`（方案可行且评审者已就地修补可修补漏洞）→ `ready`（改动留在 git 工作区，可经 `git diff` 审计）
- `rejected`（存在方向性风险/致命漏洞）→ 冻结转人工（`frozen: true` + 人工升级告警），error 内嵌 `spec-review-rejected:` 标识（完整文案 `用户指令冻结：原状态 reviewing · spec-review-rejected: …`，见[生命周期](../getting-started/03-lifecycle.md#blocked-的两种语义冻结-vs-阻塞)）

**故障与否决严格区分**：评审 run 未通过结果硬门或写入边界校验（非零退出 / 结果文件缺失或空 / JSON 非法 / status 越白名单 / mtime 陈旧 / repairs 路径越界 / SPEC 目录外越界写入 / status 与改动不一致）**不计入否决**，重试（累计上限 3 次：首次 + 最多 2 次重试），耗尽后冻结转人工（`frozen: true` + 告警），error 内嵌 `spec-review-incomplete:` 标识。两类冻结在 Dashboard 上一眼可分：`rejected` 需要人工读方案并裁决，`incomplete` 需要人工看评审器为什么没跑成。

**人工恢复双路径**（评审相关冻结）：

- **解冻**（冻结评审 blocked 的唯一恢复路径）：Dashboard/CLI 解冻经 `parse_orig_status` 解析「原状态 reviewing」→ 恢复 `reviewing` → daemon 自动重派评审（评审收口字段已在冻结时清空）。
- **`blocked → reviewing`（重新评审）**：仅对 error 前缀为 `spec-review-*` **且未冻结**（无 `frozen: true`）的历史 blocked 条目开放；入口在 Dashboard 项目页「重新评审」菜单项与 CLI `review` 命令。冻结条目在此路径被拒（`SPEC 已冻结`，见[生命周期](../getting-started/03-lifecycle.md#评审类冻结的恢复解冻而非-re_review)）。其余 blocked（熔断/合并失败/人工冻结）不开放，以免一次误操作把因熔断停下的 SPEC 重新推入自动链。
- **`blocked → ready`（担责放行）**：保留既有语义，人工裁决后直接放行进入调度。

评审期间 SPEC 处于 `reviewing` 中断态，daemon 重启自动回退 `drafted` 重走晋升链（软化与 lint 幂等，分流重判；评审者已修补的内容会被基于改进后的方案再评一次）。


### merge 修复通道与熔断

合并失败按指数退避重试（`pm.push.retry_backoff_seconds` 默认 `[300, 900]`）；连续失败达到 `merge_breaker_threshold`（复用 `agents.merge_breaker_threshold`，默认 2）后，自动 merge 被阻断并转人工处置，产生 critical 级的 `merge_streak` 困境信号。落到体感上：同一 SPEC 连续 merge 失败几次就会停止自动重试并发出红脸告警，提示你去检查 git 冲突根因，而不是让框架继续盲目重试。


### SPEC 并发在飞守卫

方案评审与实现两条车道交叉时，框架用一组守卫防止互相踩踏（`core/pm_engine/spec_review.py`、`core/pm_engine/dispatch/queue.py`）：

- **评审收尾不打回实现中 SPEC**：评审结论落地时若 SPEC 已被推进到 `implementing` / `implemented` / `testing`，跳过回退动作——评审结果落侧车文件、STATE 登记 `_review_skipped_result`（格式 `<status>@result-path=<路径>`），只清评审 run 字段；
- **实现派发前查在飞评审**：派发实现前依次探测进程表 → 评审流文件 → 活跃评审注册表的 queued 条目（陈旧锚点与探测异常一律 fail-open 放行）；命中则该条目保留队列、不消耗派发 attempt，等评审先收尾；
- **实现合并收尾补记转移**：实现合并收尾发现 SPEC 仍停在 `ready`（评审收尾晚了半步的窗口）时，先补记 `ready → implementing` 转移再推 `implemented`，保证状态轨迹完整可审计。


### fix 族谱收敛

`fix-` 前缀的修复分支可以递归派生（fix-x → fix-fix-x → …），但受深度/宽度双重上限约束（`pm.family.max_depth` 默认 3、`max_width` 默认 2）。越界时自动创建被中止，并触发 `family_explosion` 信号转人工。这条规则防住「修不好的 fix 无限派生」：层层失败最终升级人工处置，而不是继续烧钱。


### 告警分级流向

```mermaid
flowchart TD
    SIG["困境信号"] --> SEV{"严重度"}
    SEV -- critical --> ADM["Administrator 唤起"]
    SEV -- major --> ADM
    SEV -- minor/auto-resolve --> AUTO["自动解决"]

    ADM -- 处置失败 --> ARB["升级处置链（Arbiter 复现裁决）"]
    ADM -- 处置成功 --> RES["自动解决（incident 闭环）"]
    ARB -- 裁决失败 / 配额耗尽 --> ESC["升级人工告警"]
    ARB -- 裁决成立 --> RES
    ESC --> BANNER["Dashboard 红色横幅 + 运维记录"]
    AUTO --> BANNER
```

困境信号（SIGNAL_SEVERITY）按严重度分流：critical 与 major 唤起 Administrator，minor/auto-resolve 走自动解决。各信号的严重度与含义如下：

| 信号 | 严重度 | 含义 |
|------|--------|------|
| repeated_failures | major | 同一 SPEC 连续失败 |
| flapping | major | 状态机空转回路（ready↔implementing） |
| stuck | major | run 卡死停滞 |
| merge_streak | critical | 合并反复失败 |
| blocked_stuck | critical | blocked 滞留 |
| daemon_errors | critical | 守护进程异常 |
| family_explosion | major | SPEC fix 族爆炸 |
| dispatch_stalled | major | 派发停滞 |

为防止同一信号反复唤起烧钱，Administrator 的唤起有冷却期（`admin.escalation_cooldown_minutes` 默认 60 分钟）。告警的检测逻辑、分级依据与生命周期闭环机制见[保障机制](#告警系统自愈无法覆盖时升级人工)。


### 告警调查叙事（生成链已退役）

调查叙事生成链已随 `consolidate-alerts-to-ops-page` 整体退役：转人工裁决告警只以机械文案落盘（description/evidence/recommended_action/choices 等既有字段不变、alert-resolve 裁决执行链不受影响），**不再发起任何后台 LLM 调用**——告警的机械字段本身即可支撑裁决。「调查生成中…」占位与 `admin.narrative_*` 三配置键（`narrative_enabled`/`narrative_timeout_seconds`/`narrative_model`）一并移除；存量配置文件中的 narrative_* 残留键按未知键忽略，无需手工清理。

仍然保留的读侧能力：历史存量调查侧车与 Arbiter 处置报告（`.fenix/admin_alerts_narrative/<alert_id>.json`，后者由 Arbiter 升级路径原位写入）仍由告警读侧按 alert_id 合并渲染，入口为告警条目的「查看调查报告」按钮（纯展示，不承载机器语义）；告警保留上限裁剪时侧车级联删除。


### env 豁免裁决选项（inconclusive_loop）

当验证失败被 judge 裁决「全部归因环境、无产品 bug」且无 admin 放行记录时，env 豁免握手会拦截 verified 并**首次命中即升级停车**（不再自动重验——重验在环境不变时不产生新信息），SPEC 停在 implemented 等待人工裁决，告警携带三个裁决选项：

| 选项 | 语义 |
|------|------|
| `grant_env_exemption`（授予 env 豁免） | 确认失败确属环境且不可修复：落一条 env 豁免放行处置记录（DISPOSITION）并重置验证重跑 |
| `manual_fixed_reverify`（人工已修复·重置验证重跑） | 人工已修复环境：清场景与验证计数器后重置验证重跑，下一轮按真实结果裁决 |
| `abandon`（撤销丢弃） | 放弃该 SPEC（软删除归档，留处置痕，不可自动恢复） |

**授予豁免后的 verified 链路**：`grant_env_exemption` 先落放行记录（created 晚于触发它的 inconclusive_loop 信号，天然通过时效校验），再重置验证；重验后 judge 再次裁决全 env 时，握手守卫查得新鲜放行记录 → 豁免清单作为 verified 依据合法生效，验证报告带 `admin_disposition_backlink` 处置回链（记录放行人选择与审计文本），之后走既有 verified → done → 自动推送链。不放行记录则永不落 verified——豁免不得自我批准。

同一升级同时写 inconclusive_loop SIGNAL 唤起 Administrator（可自动核查验证环境）与人工告警（可一键裁决）；两者竞争由「同 SPEC 最近一条放行处置记录」的幂等锚点收敛，留痕完整可审计。


### 相关文档

- [配置参考](../reference/09-config.md) — 上述全部键的默认值/范围/生效方式
- [Dashboard 操作手册](08-dashboard.md) — 告警横幅处置入口
- [文件与数据地图](../reference/10-artifacts.md) — admin_alerts.json 告警记录位置
- [安全与隐私](17-safety-privacy.md) — 防自批设计底线、数据落盘敏感面与外部调用边界
