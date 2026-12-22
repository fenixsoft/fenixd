# 治理与保障

> 最后更新：2026-12-21 ｜ 适用版本：≥ v0.2.31

本页梳理 Fenix 的保障机制与调度治理规则。保障机制部分按声明 lint、门禁与运行时守卫等层次，说明各自拦什么、看到什么现象以及如何解除；调度治理部分给出预算、退避与熔断规则的数值口径和配置键。

## 保障机制

框架不可能永远正常运行：模型可能写错文件路径，验证场景可能被环境问题污染，实现 Agent 也可能陷入无效重试。Fenix 为此构建了一套纵深防御体系，从 SPEC 注册那一刻起，可能出事的每个环节都有多层机制覆盖。内层拦截确定性错误，外层兜住意外情况。声明 lint 在提交前拦截格式与路径错误；状态机转移门与产物硬门在关键节点做确定性校验；运行时守卫在 Agent 执行期间实时拦截越权操作；自愈链路在异常中断后自动恢复到可调度状态；告警系统则在自愈无法覆盖时升级人工。

### 声明 lint：在错误进入流水线之前拦截

SPEC 从 `drafted` 被晋升为 `ready` 之前，框架会检查它在 `tasks.md` 的 `## Deliverables` 段写下的交付声明。这道门要拦住的是「SPEC 自身的交付声明写错了」，代码 bug 不在它的职责内：路径用了占位符，`kind: modify` 指向目录或不存在的位置，或者写的是仓库外的绝对路径。这类错误如果放过，后续整个实现 run 会在收工对账时白白失败，浪费一轮 Agent 运行预算。

**拦什么**：声明须满足以下确定性规则，另外还会校验 `tasks.md` 的任务分组格式。

1. 路径含 `<` / `>` 模板占位符，守卫会静默跳过该条目，形同虚设；
2. `kind: modify` 指向主树目录而不是具体文件，目录无法逐文件对账；
3. `kind: modify` 或 `kind: reference` 指向的路径在主树不存在；modify 是改既有文件，reference 是引用既有文件，不存在即声明有错；
4. `kind: new` 在仓库内有唯一同名文件命中，疑似笔误；零命中或多命中放过，交给后续层兜底；
5. `kind: modify` 或 `kind: new` 的路径被 `.gitignore` 排除，在任何分支都不可交付；
6. 路径解析后不在项目根内，仓库外路径不可交付。

这些规则只拦确定性无效形态；lint 自身故障时一律放行，不因检查器的问题阻塞流水线。同一轮还会检查任务分组标题是否符合 `## <编号>. <标题>` 格式，编号后的点号可省略，`## 1 标题` 也合法，否则下游任务进度解析会丢失。晋升时还会先做一次软化：本意是「引用」却被写成 `kind: new` / `kind: modify` 的 gitignored 或仓库外路径，会自动降级为 `kind: reference` 并写入审计记录，减少误拦。

**你会看到什么**：晋升被拒绝，SPEC 停在 `drafted`，`STATE.md` 里写入错误明细；Dashboard 或 CLI 反馈会说明是哪条声明命中了哪条规则。若命中模板占位符，晋升时可能不报错，而是在后续收工核对时才暴露。

**怎么出去**：按错误明细修改 `tasks.md` 的 `## Deliverables` 段，即把目录改成具体文件、修正路径或 `kind`、去掉占位符，再重新晋升。

出题阶段另有落盘守卫：验证场景首次写入时，所有场景的步骤与断言必须是空数组，即纯骨架。这迫使 Agent 先落骨架再分批补全，避免一次性写入全量带内容的场景让出题进度条长时间停在 0%。

这类错误在消耗实现 run 预算之前就被拦下。因此看到 SPEC 停在 `drafted` 且带声明类错误时，先改声明，不要反复点晋升或重试派发。完整规则与软化编排见[交付物声明机械化前置约束](spec/knowledge/domains/implementer-lane/declaration-premechanize.md)与[交付物声明对账与裁决流水线](spec/knowledge/domains/implementer-lane/deliverable-declaration-triage.md)。

### 门禁：在关键节点做确定性校验

声明 lint 是提交前拦截；门禁则在 SPEC 生命周期的每个关键节点上做结构化校验，不依赖 LLM 判断，只读数据结构是否合规。门禁覆盖的维度如下：状态机转移门控制状态流转的合法性，产物硬门校验验证报告的分类与证据完整性，环境门在验证环境异常时阻止误判。

#### 状态机转移门

SPEC 的 11 个状态只允许合法转移。非法转移，比如从 `done` 直接跳回 `ready`，会被状态机拒绝，`STATE.md` 不会写入不一致的状态。

人工冻结同样作用于状态机：在 Dashboard 或 CLI 冻结 SPEC 后，冻结标记写入 `STATE.md` 的条目，此后所有自动链路对该 SPEC 状态的改写都会被拦截。冻结期间它稳定在 `blocked`，不参与调度，也不被自动恢复。冻结支持定时解冻，`frozen_until` 字段到期后自动解除。

因此状态轨迹不会出现跳变或相互矛盾的状态；你在 Dashboard 上看到的状态就是调度器实际认可的状态。

#### 冻结即停在跑 agent

冻结不只挡住新的派发，还会终止该 SPEC 名下**已经在跑**的 agent。评审、实现、验证、修复与 fast-track 等全部角色都在其列。

冻结、解冻与删除对在跑 run 的处理如下。

| 方面 | 行为 |
|------|------|
| 列表页看到冻结标签 | 该 SPEC 状态为 `blocked` 并带冻结标记；在跑的 run 会在最长约 10 秒内收尾为「冻结终止」，并在 run 产物里留下终态行 |
| 框架终止在跑的 run | 先对当前 worktree 做一次 WIP checkpoint 保全未提交现场，再终止进程；等待宽限（最长 10 秒）后仍存活则强制结束。被冻结终止的 run 不重试、不重派、不翻转状态；保留分支与实现 run 记录，并写入独立的冻结保持标记（与取消保持互不读写） |
| 解冻后如何续做 | 解冻时若保留分支相对 main 有未合并提交，会在保留分支上自动续做；无分支、零提交或载体不可用时走普通重派（从零开始），并留一条 WARNING 记录 |
| 删除先停后删 | 删除（软删除）一个 SPEC 前，框架先终止其名下全部在跑 run 并等待终态，之后才移动目录、剔除 STATE 条目；等待超时则返回失败，不会留下半删状态。daemon 未受 supervisor 托管时，带在跑 run 的删除请求会被拒绝受理 |

取消保持态的「恢复运行」入口见[生命周期](../getting-started/03-lifecycle.md)。

点击冻结后不用再等 run 自己结束，也不怕它继续改文件；解冻不是从零开始，保留分支上有提交时会接着做。细节见[冻结即停在跑 Agent](spec/knowledge/domains/project-management/freeze-stop-inflight-agents.md)与[删除即停在跑 Agent](spec/knowledge/domains/project-management/delete-stop-inflight-agents.md)。

#### 产物硬门

验证运行完成后，planner-judge 会为每个未通过的场景补充分类与证据，随后框架对增强后的报告做硬校验。

**拦什么**：

- 每个未通过的场景必须有合法四分类之一：`product-bug` / `test-defect` / `flaky` / `env`；
- 每个未通过的场景必须附证据，可以是失败断言列表、截图路径或首个失败步骤；
- 每条失败断言必须被单独归类并附非空证据，归因条目数必须等于失败断言数，防止有产品缺陷被淹没在整批豁免里；
- 归为 `product-bug` / `test-defect` 的场景状态必须是 `failed`，不是则强制改写并在报告里标注「已修正」，不信任模型自报的状态值；
- 洗白检查：全部场景失败即 0 通过却要判 `verified`，或把 `env` 分类的失败当作豁免理由直接放行，都会被拒绝；
- fast-track 结果须结构完整，即场景、结果与判定字段齐全；须场景全量执行，设计集与执行集逐字一致，防止静默遗漏；每个未通过场景须带分类与证据；
- 读侧门禁：裁决结果不在允许集合内或不可解析时一律按失败处理，不拿来推进状态；验证报告写回侧同理，结构化数据不可用时不写空报告，直接阻断状态推进。

结论归因在框架侧按证据级别计算：有算法标签或截图加失败断言归因时判为证据支撑；涉及视觉现象但无截图佐证时判为待视觉佐证；其余判为推测。若全部打回场景的归因级别都是推测，框架会抑制 bug-found 打回，宁可转重验或写 error 待人工复核。多个场景套用完全相同的硬编码归因文本也会被查重拦下。

**你会看到什么**：报告被拒绝或场景被机械改写，本轮不能走到 `verified`；读侧拿到不可解析的裁决结果时，SPEC 会被阻断并留下 critical 告警，不会悄悄失败或悄悄通过。

**怎么出去**：按报告错误补分类、补证据或重跑验证；如果是模型误判了状态，以机械改写后的 `failed` 为准去做修复。

验证「全绿」但带不合格分类或证据的报告不会被当成通过。因此如果 SPEC 卡在报告校验相关阶段，先看报告里的分类与证据缺口，再决定补报告还是改产品。功能与检查细节见[裁决结果完整性](spec/knowledge/domains/verdict-adjudication/verdict-result-integrity.md)、[裁决证据分类](spec/knowledge/domains/verdict-adjudication/verdict-evidence-taxonomy.md)、[验证报告落盘即入库](spec/knowledge/domains/verify-pipeline/verification-report.md)与[错误归因降噪与取证判读](spec/knowledge/domains/run-resilience/error-attribution-denoise.md)。

#### 环境门

验证场景失败不总是产品缺陷。mock 步骤斩断事件流导致页面 DOM 不更新，被测实例失联，或者客户端渲染应用冷启动白屏，都可能让场景失败。如果把这类失败当产品缺陷，会触发不必要的修复子 SPEC，白白消耗实现预算。

**拦什么**：场景结算后，框架检查失败场景的步骤序列与环境探针。若失败项是纯等待超时且探针确认实例失联，或客户端首帧证据显示白屏，场景会降级为 `blocked-env` 而非普通失败。

**你会看到什么**：场景状态显示为 `blocked-env`，SPEC 详情页标记环境阻塞，并升级送人工复核；这些场景不进入产品归因管道，不会触发修复子 SPEC。

**怎么出去**：修复验证环境后重跑验证，或按[验证失败全部归因环境时的人工裁决](#验证失败全部归因环境时的人工裁决)承认环境豁免并继续。

环境问题不会被误判成产品缺陷，也不会因为简单放行而掩盖真实渲染问题。因此看到 `blocked-env` 时先查环境，不要急着重派实现。细节见[验证环境门](spec/knowledge/domains/verify-pipeline/verify-environment-sanity-gate.md)与[裁决 env 豁免与 admin 升级链握手](spec/knowledge/domains/verdict-adjudication/verdict-env-exemption-handshake.md)。

### 运行时守卫：Agent 执行期间的实时拦截

门禁在状态转换等关键节点拦截；运行时守卫则在 Agent 执行期间持续看守。守卫或作用于工具调用时的实时拦截，或作用于流水线层面的收工对账。

#### 工具调用时的实时拦截

工具调用时的实时拦截包含以下守卫。

| 守卫 | 拦什么 |
|------|------|
| worktree 隔离 | Agent 在 worktree 中运行时，写文件工具若指向主树而不是 worktree 会被拒绝，纠偏提示会给出 worktree 内的相对路径；用 `..` 逃逸出 worktree 的路径穿越同样被拦截 |
| 图片读取守卫 | 模型不支持图片输入时，阻止 verifier / planner 读取 PNG/JPG 文件，避免把截图送进对话导致请求失败、整轮作废 |
| 场景分批守卫 | 前文出题阶段的纯骨架落盘守卫 |

这些守卫各自独立、互不耦合，任一触发都不影响其他守卫的行为。

你不需要在每轮运行后检查主树是否被写脏；被拦的写盘会在当轮显式报错，不会变成事后事故。细节见[工作区隔离](spec/knowledge/domains/worktree-vc/worktree-isolation.md)。

#### 收工守卫：完成声明前的最后对账

实现 Agent 完成代码编写后、提交前，收工守卫会机械核对以下事项。

| 守卫 | 核对内容 |
|------|------|
| 零变更守卫 | 检查 run 内是否产生了新提交；声称成功但既无新提交也无编辑/写文件调用的 run 会被判失败并重新派发 |
| 交付物守卫 | 从 `tasks.md` 提取 Deliverables 声明，逐条检查声明路径是否在分支上真实存在；缺件阻塞收工，缺件的裁决细节见[交付物声明对账与裁决流水线](spec/knowledge/domains/implementer-lane/deliverable-declaration-triage.md) |
| 修复轮次预算 | 同一失败链的修复轮次上限为 2 轮；超限回落常规重派通道 |
| fast-track 硬检查 | 判定 bug-found 时自动升级 full 模式继续修复 |
| 实现尝试预算 | 实现 run 的启动次数另受 `agents.impl_run_budget` 约束，耗尽转 `blocked` 交人工 |

以上对账都是确定性机械检查，不依赖 LLM 判断。

空跑、缺件或无限修复不会悄悄通过；你在列表页看到 SPEC 反复回到实现或转 `blocked` 时，结合 error 里的缺件清单或预算耗尽提示，就能判断是哪道守卫在起作用。细节见[实现者交付门](spec/knowledge/domains/implementer-lane/implementer-deliverable-gate.md)。

#### 声明路径修正的写回位置

judge 裁决「声明路径是笔误、实际路径是 X」这类修正时，写回目标按**生效声明命中层**判定，并不固定写主树：声明在 worktree 内生效就写入该 worktree 并随分支提交；命中主树声明就写主树；声明只存在于不可写层时走 dispute 审计核销。修正落地后按守卫读取基准 worktree > branch > main 复检，读回仍是旧路径即判修正未生效；同一路径反复出错会触发独立的熔断计数，防止修正循环空转。

框架修正声明后不需要你手工再改主树；若同一路径反复报错，说明修正没有写回生效层，框架会停下转人工，不会无限重派。细节见[声明修正写回层契约](spec/knowledge/domains/implementer-lane/relocation-writeback-layer.md)。

### 自愈链路：异常中断后的自动恢复

即使有 lint、门禁和守卫，运行时仍会出现 Agent 崩溃、daemon 异常退出或 worktree 残留等情况。自愈链路的目标是在不丢失状态、不浪费钱的前提下，把这些异常自动修复到可继续调度的状态。

#### Boot recovery：daemon 重启后的状态回退

daemon 由 supervisor 托管，异常退出后自动拉起。重启时框架把所有处于 `implementing` / `testing` 中断状态的 SPEC 自动回退为 `ready`，同时清空陈旧的 run 字段、重置重试计数，重新进入调度池。这个回退是设计行为而非数据丢失：中断状态的 SPEC 本来就没有完成的 run，继续停在 `implementing` 只会卡死调度。停留 `drafted` 的存量 SPEC 也会在兜底扫描时被自动晋升，前提是 `promote_mode` 为 `auto`。

daemon 重启后不用手工把卡在中断态的 SPEC 放回队列；它们会被重新发现并派发。细节见[恢复连续性能力域](spec/knowledge/domains/recovery-continuity/_domain.md)。

#### 恢复闭环复查

每次自动恢复都会登记观察项，在可配置的复查间隔后复查该 SPEC 是否真实恢复推进。若复查发现仍然停滞，会上报派发停滞信号。

自动恢复不是终点；如果它恢复了却卡在别处，会再次升级为停滞告警，你可以据此介入。细节见[恢复后观察](spec/knowledge/domains/recovery-continuity/post-recovery-patrol.md)。

#### Run sweeper：清理悬空 run

运行期扫除器定期检查 `.fenix/runs/` 目录中的 run 状态：进程已退出但状态仍显示「运行中」的 run 会被标记为超时终止，释放调度锁，防止 Agent 进程崩溃后残留的 run 状态卡死整个调度循环。

进程崩溃不会让 SPEC 永久占用并发槽位。细节见[运行期 run 扫除](spec/knowledge/domains/run-resilience/runtime-run-sweep.md)。

#### Worktree 遗产清理与 autostash 回收

每个实现 run 的 worktree 在创建时登记到活动集，run 结束后进入遗留宽限期；宽限期内保留供参考，超时后由扫除器回收。派发前若主树有未暂存修改，框架会自动暂存，即 autostash，确保 worktree 创建和分支操作的原子性。滞留的 autostash 条目由定时回收器兜底回收：先尝试合并回主树；发生冲突时按下面的分诊规则逐文件处置，绝不静默丢弃。

异常中断留下的 worktree 与暂存不会无限堆积，也不会因为自动回收而吃掉你的未提交改动。细节见[主树 WIP 清扫](spec/knowledge/domains/worktree-vc/maintree-stray-wip-sweep.md)。

#### stash pop 冲突三分诊

autostash 条目的 `git stash pop` 也可能撞上冲突。框架按现场把冲突分情况处置，全程**不丢弃任何 stash 条目**：

1. **三方重试**：用 stash 父提交、恢复时刻 HEAD 与 stash 内容做三方合并，能干净合出即直接恢复；
2. **恢复提交只入库冲突路径**：取回 stash 侧内容，再只把本次冲突路径提交入库，留下可审计的处置记录；
3. **兜底落工作区**：至少把 stash 内容完整落回工作区并登记处置记录，绝不强制覆盖、静默丢弃。

stash 条目一律保留记账，不自动 drop，可经 `git show <sha>:<file>` 找回；分诊后仍有冲突残留时主树保持半合并状态，交人工处置。回收器只在调度器空闲时触发，不与正常派发竞争。

自动暂存和回收不会丢掉你主树里的改动；看到主树停在半合并冲突态时，说明需要人工解冲突。细节见[stash pop 冲突处置](spec/knowledge/domains/worktree-vc/stashpop-conflict-treatment.md)。

#### 合并前检查 SPEC 目录是否有未提交改动

把实现分支合并回主树，即 merge-back，前有前置检查。若 `spec/changes/<spec>/` 目录在主树存在未提交编辑，含未跟踪文件，说明有别的会话正在改这份 SPEC 的任务书或设计文档；此时合并会把「文档改动」与「代码改动」搅进同一提交。

守卫的处理是**有界顺延**：默认每 60 秒一轮、至多 3 轮，总计约 3 分钟，`mergeback.spec_dir_inflight_retry_delay_seconds` 与 `spec_dir_inflight_max_rounds` 可调。顺延期间不重派实现轮、不消耗预算；超限后回落人工通道并产生 merge 熔断告警。守卫自身解析失败时放行，不因守卫故障阻塞正常合并。

你在主树改同一份 SPEC 文档时，后台合并会先等一会儿，不会把两份改动混在一起；超过等待上限你会收到告警去人工合并。细节见[merge-back 合并回主树](spec/knowledge/domains/worktree-vc/merge-back.md)。

#### 重启协议

daemon 的唯一受支持启动路径是经 supervisor 托管：`/fenix-setup` 第 7 步与 Dashboard 项目页「启动」会用带项目名的 systemd 服务拉起 supervisor，服务缺失时自动生成并启用，supervisor 再拉起 daemon。systemd 监督的是 supervisor：崩溃自动拉回，熔断或放弃看护时不拉回，并开机自启。停止时先写 `.fenix/stop` 再向 daemon 发终止信号，supervisor 随后退出。

daemon 运行状态分为三态：`managed` 为受托管；`unmanaged` 为裸 daemon，进程在跑但无 supervisor，重启请求无人消费；`stopped` 为未运行。daemon 启动自检发现未托管时会落告警并升级人工。项目的启停通过 `/fenix-dashboard` 或 `/fenix-setup` 操作。

Dashboard 项目页显示 `unmanaged` 时，自动恢复与自愈重启不会生效；经 Dashboard「安装托管」或 `/fenix-setup` 恢复托管即可。细节见[supervisor 托管](spec/knowledge/domains/daemon-runtime/supervisor-hosting.md)。

#### 代码陈旧自愈与启动失败熔断

daemon 进程持有的是启动时刻的代码副本，在自我开发场景下「代码陈旧」是常态而非异常。框架每 30 秒检测一次代码文件是否有新改动；命中后持续标记陈旧并落 `stale_code` 的 warning 告警，直到重启刷新或磁盘代码回退才解除。该告警写入即自动标记已处理：不进人工告警横幅与待处理队列，只在运维记录页与历史区可见。

陈旧自愈的触发条件需同时满足：检测到陈旧，`stale_code_selfheal.enabled` 为真且缺省开启，项目受 supervisor 托管，并且没有待消费的重启请求。空闲判定要求三源皆空：没有活跃的 planner / implementer / verifier / judge 运行；没有在飞 agent run，含 spec-review 评审；admin 处置池没有在途任务。连续空闲达到 `stale_code_selfheal.idle_confirm_seconds`，缺省 600s，后 daemon 写重启请求，由 supervisor 执行优雅重启。未托管项目即 `unmanaged` 不自愈：写了重启请求也无人消费，只维持陈旧告警，等你安装托管。

自动重启可能把无法启动的新代码带进来：daemon 启动后 60 秒内退出计为一次启动失败，连续 3 次失败后停止自动拉起，写熔断标记 `.fenix/supervisor_fused` 并产出 critical 告警。人工恢复路径：修复代码 → 删除 `.fenix/supervisor_fused` → 重启 supervisor；或直接重启 supervisor 进程，此时计数与熔断不被新进程继承。daemon 存活超过 60 秒会重置连续失败计数。关停 `stale_code_selfheal.enabled: false` 是另一退出通道：陈旧状态与告警仍产生，只是不再自动触发重启。

开发 Fenix 自身时，改了代码不用手动重启 daemon，它会在空闲时自行规划重启；如果新代码起不来，连续失败 3 次会熔断停转并告警，按上面的路径清除熔断标记后恢复。细节见[代码陈旧自愈](spec/knowledge/domains/self-evolution/stale-code-selfheal.md)。

#### 重启冷却与自触发识别

自愈重启本身也可能形成正反馈：重启后新进程很快又判陈旧，再重启。因此每次自愈重启都向 `.fenix/restart_history.jsonl` 追加记录，超过 24 小时的条目在检测点清理；触发前依次施加冷却与自触发识别。

先是冷却。`cooldown_window_seconds`（缺省 1800s）窗口内自愈重启次数达到 `cooldown_threshold`（缺省 3），**或**冷却锁存未到期时，跳过触发并清零空闲计时；锁存时长自首次进入冷却起算，为 `cooldown_duration_seconds`，缺省 600s，它确保冷却期满前不再触发。首次进入冷却会落 warning 告警；冷却期间陈旧告警仍保持显示，只是不再触发重启。

再是自触发识别。距上次自愈重启不足 `self_triggered_window_seconds`（缺省 300s）又检测到陈旧再现时，判为自触发型陈旧，只记 WARNING、不写重启请求，窗口过期后由后续周期照常收尾。连续自触发次数以「重启周期」为单位累计，达到 `self_triggered_threshold`（缺省 3）的那一次升为 critical 告警，交人工判断是否为 evo run 或代码更新形成的循环。

冷却与自触发识别**没有独立开关**：整体关闭即 `stale_code_selfheal.enabled: false`，缺省行为不变。相关键在 `.fenix/config.yaml` 配置并 30 秒热更新生效，缺省依次为 1800 / 3 / 600 / 300 / 3，非正整数回退缺省，`0` 不等效关闭；Dashboard 面板未暴露，详见[配置参考](../reference/09-config.md#stale_code_selfheal代码陈旧自愈)。

如果同一份代码反复触发重启，冷却与自触发识别会自动踩刹车，避免把在飞评审或实现反复杀掉；看到自触发循环的 critical 告警时，去查是不是 evo run 在改自身代码造成循环。细节见[自愈重启冷却](spec/knowledge/domains/self-evolution/stale-selfheal-cooldown.md)。

#### 陈旧悬空超时硬上限

陈旧自愈在「非空闲」时会一直等。若陈旧为真却始终等不到空闲窗口，即悬空，超过 `stale_code_selfheal.max_dangling_seconds`，缺省 14400 秒即 4 小时，`0` 表示关闭，框架不再等全空闲，直接走规划性重启。超时触发时落 warning 告警，进入人工待处理视图并按 60 分钟去重，提示「自愈被长期非空闲状态压制，已强制重启」。

长期有 run 在跑时，代码更新仍会在 4 小时后借规划性重启生效，同时给出待处理告警说明为什么被迫中断在跑任务。

### 告警系统：自愈无法覆盖时升级人工

上述机制覆盖了大多数异常，但有些情况无法自动化处理：merge 冲突的根因是 git 历史分歧，SPEC 卡在 `blocked` 且自动恢复无效，或者同一 SPEC 反复失败但每次失败原因不同。告警系统就是把框架无法解决的问题升级给人的通道。

#### 告警检测

守护巡检在每个调度周期执行一次，检测多类困境信号，每个信号都有独立的检测逻辑与判定阈值。`repeated_failures` 表示同一 SPEC 连续失败，`flapping` 表示状态机空转回路 `ready` ↔ `implementing`，`stuck` 表示 run 卡死停滞，`merge_streak` 表示合并反复失败，`blocked_stuck` 表示 `blocked` 滞留，`daemon_errors` 表示守护进程异常，`family_explosion` 表示 fix 族爆炸，`dispatch_stalled` 表示派发停滞等。

这些信号是你在运维记录页和红色告警横幅里看到的主要告警来源；每种信号有独立阈值与处置路径，并非所有告警都指向同一问题。

#### 分级流向与冷却

困境信号按严重度分流：`critical` 与 `major` 唤起 Administrator，`minor` 与 `auto-resolve` 走自动解决。Administrator 的唤起有冷却期：同一信号在冷却期内只记日志不重复唤起，防止反复触发导致的告警风暴。冷却期的配置键是 `admin.escalation_cooldown_minutes`，具体默认值见[告警分级流向](#告警分级流向)。

同一问题不会在一段时间内反复拉起昂贵的处置会话；看到告警不代表后台在反复烧钱。

#### 告警生命周期闭环

告警产生后，关联 SPEC 的状态变化会自动回写告警并标记为已自动闭环，这些变化包括恢复或验证通过、到达 `done` / `pushed` 终态或离开 `blocked`。告警写入时会记录结构化触发条件，使闭环判定有明确依据而非猜测。

常规升级告警在 Dashboard 红色横幅展示，环境阻塞告警在 SPEC 详情页标记 `blocked-env`。这些告警最终都写入 `admin_alerts.json`，运维记录页统一展示，每条告警带信号类型与严重度，以及证据、建议动作和可选项，打开即可裁决，不再等待后台生成调查报告；历史调查报告仍可在告警条目里查看。

SPEC 修好并离开阻塞态后，旧告警会自动关闭，不用手工清；若还想看历史记录，去运维记录页。细节见[告警生命周期](spec/knowledge/domains/admin-ops/alert-lifecycle.md)与[人工升级告警](spec/knowledge/domains/admin-ops/human-escalation-alerts.md)。

#### 请求型信号前置探测与处置回写

请求型困境信号，即 `verify_regression_missing` / `verify_contract_missing` / `build_artifact_paths_missing`，在摄取时先做一次**只读前置探测**：诉求若已满足，比如 `verify.yaml` 其实已补上，直接标记已处理并留痕，不再唤起 Administrator。反之，唤起后 admin 处置到达终态时结果回写信号，人工触发与豁免路径同样留痕，形成「信号 → 处置 → 回写」闭环。

你补上 `verify.yaml` 或回归场景后，不必再等管理员被唤起；已经解决的问题不会再制造新告警。细节见[请求型信号前置探测与处置回写](spec/knowledge/domains/admin-ops/signal-preprobe-handled-writeback.md)。

#### 告警降噪治理

`daemon_errors` 类告警有指纹级降噪：daemon 重启后的首次扫描对既有指纹冷却 30 分钟，避免「每次重启都把陈年错误重新喊一遍」；同一指纹的重复条目合并计数。项目级抑制体现在两处：`dashboard.yaml` 中 `fixture: true` 的 fixture 项目，其错误不产生告警；「SPEC 已交付但声明内容缺失」只提醒、不冻结 SPEC，交付后的产物漂移是提醒，不是事故。

守护进程偶发错误不会在每次重启时刷屏，已交付 SPEC 的内容漂移也不会突然冻结你的项目。细节见[异常状态探测口径](spec/knowledge/domains/admin-ops/admin-monitor.md)与[告警降噪与归因取证](spec/knowledge/domains/run-resilience/error-attribution-denoise.md)。

### 台账准入：哪些审查发现会进台账

代码审查产出的发现并非全部进入台账。准入规则只保留有限缺陷集：`critical` 或 `major` 档位的发现一律入账；`minor` 只在类别为 `correctness`（正确性）或 `security`（安全）时入账；`info` 与其余评判类发现（风格、命名、一致性、可维护性等）在入账入口直接丢弃。回归来源的条目（`regression-` 前缀类别）不受此限制，照常入账走既有当日重修通道。

准入档位在设置页「质量」页签「代码质量」卡片的「台账准入」下拉控制，默认「仅缺陷（defect）」；「全部（all）」恢复旧的全量入账行为，作回滚通道。非法值回退默认档并留一条告警日志。

丢弃有计数：每轮审查落账后，入账、相似合并与准入丢弃三个数字显示在项目页「代码审查」分面的「上轮入账」一行。正常态下丢弃计数接近 0；它持续偏高说明审查器的上报口径发生了漂移，值得排查。与「自动修复代码问题」的修复节奏门限（severity 分级挂起）分工明确：准入管什么进台账，门限管进台账的什么当天修，两者互不联动。

细节见[审查台账准入门](spec/knowledge/domains/code-review-lane/review-ledger-admission.md)。

### 审查在分片未派完时收工：早退判定与即时接管

全仓审查由审查 agent 自主切批并派子代理并行审查，偶尔会出现 agent 在部分分片尚未派完时就主动收工的情况：进度停在半途，质量页的覆盖数字不满，终态降格为 partial 并出现覆盖缺口告警。框架对这种形态有专门的机械判定与分钟级补救，不需要人工重跑整轮审查。

**框架怎么判定**：审查在派发批次前会先声明批次计划，run 收尾时框架把计划与实际产物覆盖对账，零结果行的批记「计划缺批」。计划缺批、且这轮执行本身干净收场（没有触发限流止损、没有出错、没有超时，也不是重启排水收场）时，框架判这轮审查为「早退」，即分片未派完就收工。判定只看框架自己算出的对账结果，不解析审查的回复措辞，限流、超时等环境性收场不会被误判进来。

**同迭代即时接管**：判为早退后，框架不等下一个巡检周期（默认 5 分钟），立即在同一处理流程内派发续审。续审只审剩余清单，并直接沿用主 run 已写定的未派发批次计划，不重新规划，接管目标是主 run 收尾后一分钟内派出续审。既有守卫全部保留：夜间静默窗顺延、单飞、续审轮次上限与限流归因任一不放行时，接管回退为原有巡检周期通道，待补审清单不丢失。

**连续早退提醒**：连续两个全仓审查都早退时，运维页出现一条提示级告警 `code_review_early_exit`（同日只提示一次），说明这个失效面反复出现，值得核查审查配置（触发时点余量、并发上限）或模型行为；一轮正常收工即清除计数。该告警只做提醒，补审始终由接管与巡检通道自动完成。

细节见[审查早退即时接管](spec/knowledge/domains/code-review-lane/review-early-exit-takeover.md)与[覆盖缺口终态降格与续审武装](spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md)。

### 审查限流风暴止损：停派不自审，续审补齐

全仓审查并行派出多个子代理时，若模型网关持续限流（连续多个子代理派出后立即失败），审查会触发止损：立即停止派发新的子代理，收齐已派出分片的结果后收工，并在完成统计行带上风暴标记。剩余文件**不会**由审查 agent 自己逐个补审：深夜把数百个文件塞进同一个上下文的自审既昂贵又浅，还会让覆盖数字失真。

止损收场按覆盖缺口处理而不是按成功收场：当轮终态降格为 partial 并出现覆盖缺口告警，剩余清单进入自动续审。续审沿巡检通道在下一周期派发（刚遇风暴，退避一个巡检周期是自然选择），续审并发降为 1 以避免再次触发限流；全仓审查的兜底水位要等续审把覆盖补齐后才推进，补齐前不会误记「全仓已审完」。当期审查（窗口档）遇风暴收场不进入续审链：告警照常提示，未审文件由下一轮全仓兜底与文件再变更重新覆盖。

细节见[全仓审查并发约束与 429 节流](spec/knowledge/domains/code-review-lane/repo-review-concurrency.md)与[覆盖缺口终态降格与续审武装](spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md)。

### 修复写入卫生：自动修复的三条写入纪律

自动修复 agent 修改代码时受三条写入纪律约束，框架在每批修复收尾后按该批分支的提交机械扫描并留痕。扫描只度量与留痕，不阻断该批合回，也不触发重试：

| 规则 | 说明 |
|------|------|
| 不新增注释与 docstring | 默认不写解释性注释；例外只有忽略标记（`[fenix-ignore:<编号>]`）与至多一行的非显然行为说明，且说明里不引用条目编号 |
| 不写台账编号注记 | 不在代码里新增 `code-review item <编号>` 一类的注记；既有注记不顺手清理（清单外改动禁令不变） |
| 每条修复有界 | 单条修复的产品代码改动不超过 30 行（测试、配置、文档不计）；确实无法更小时在该条结果的 reason 字段说明原因 |

扫描产出三项指标：新增注释行数、编号注记行数、超限条目数。任一非零时以告警级日志留痕，并累加进该修复链的链级汇总快照；三项全零则记一条普通日志。指标长期偏高说明修复器在悄悄膨胀代码，可以在运行记录里按批次核对提交内容。

细节见[自动修复车道编排](spec/knowledge/domains/code-fix-lane/code-fix-lane.md)与[code-fix 修复 agent](spec/knowledge/domains/code-fix-lane/code-fix-agent.md)。

### 机制衔接：纵深防御的完整链条

回顾各层机制的衔接。声明 lint 在 SPEC 撰写阶段拦截格式与路径错误，零成本拦截，不消耗 Agent run；门禁在状态转换和报告校验时做结构化硬校验，只信数据结构，不信 LLM 判断；运行时守卫在 Agent 执行期间拦截越权操作，如 worktree 隔离、图片读取禁止与场景分批；自愈链路在异常中断后自动恢复到可调度状态，涵盖重启恢复、恢复复查、run 扫除与 autostash 回收；告警系统在自愈无法覆盖时升级人工。各层之间逐级兜底。需要了解具体阈值与运维参数时，参见[调度治理规则](#调度治理规则)；需要了解配置项的完整清单，参见[配置参考](../reference/09-config.md)。

遇到拦挡时先判断它出自哪层机制：声明问题改文档，报告问题看分类与证据，运行期问题看错误信息与守卫，异常中断则看自愈与告警记录；大多数情况下不需要急着重派一轮。

## 调度治理规则

Fenix daemon 自动调度 SPEC 时受一组预算、重试与熔断规则约束，目的是防止无限烧钱、无限重试与状态空转。理解这些规则之后，SPEC 卡住时就能判断是哪条规则在起作用，以及该动哪个配置键。下面先交代**调度节拍**，即 SPEC 靠哪些事件源被唤醒、兜底扫描为什么是 30 分钟；后面各节讨论的预算、退避与熔断，都作用在这套节拍之上。

### 实现者任务书完成度硬门

实现者说「做完了」不等于真的做完了。实现与 fast-track 的 run 在正常退出之外，还必须通过**结果产物硬门**才会被标记为成功：框架读取本轮 run 的结果文件，核对任务书里的任务是否全部勾选、自报的完成清单是否与勾选一致，以及 partial 即部分完成的申报是否如实。

**拦什么**：声称成功但任务书有未勾选任务，或完成清单与勾选不符，或借 partial 掩盖未完成项，都会被判失败。做不完时实现者应以 partial 收工并如实登记未完成项；partial 不是成功，不进 `implemented`，走失败与重派通道并消耗实现尝试预算。

**失败后怎么续**：硬门失败不废弃整轮。worktree 与 run 现场保留，按既有退避序列以同一 worktree 与会话原地续做，续做轮会拿到缺口任务清单与失败类别，不需要重新推导剩余范围；连续失败由既有的瞬时故障退避与实现尝试预算约束，不新增独立重试计数。

Agent 说「做完了」但任务书没勾完，或报 partial 却想混进 `implemented`，都会被拦下；失败后它会带着缺口清单原地续做，不会白费一整轮。细节见[验证完成门](spec/knowledge/domains/verify-pipeline/verification-completion-gate.md)与[实现者交付门](spec/knowledge/domains/implementer-lane/implementer-deliverable-gate.md)。

### 调度节拍：SPEC 何时被唤醒

在讨论预算与退避之前，先说明 SPEC 靠什么被唤醒去派发。答案以事件驱动为主，辅以多层定时兜底，并非单一轮询。

#### 唤醒源全景

| 唤醒源 | 间隔 / 时机 | 做什么 |
|--------|------------|--------|
| **文件监听器** | 2 秒（比对 `STATE.md` 校验和） | 状态一变即为该 SPEC 产出事件并派发（**正常路径**） |
| **定时拾取** | 60 秒 | 检查 `start_after` 已到期的 SPEC 并派发（哨兵 `manual` 的 SPEC 永不参与到期检测） |
| **恢复闭环复查** | 60 秒 | 复查到期的恢复观察项（见下方盲区） |
| **配置热更新** | 30 秒 | 配置文件 mtime 变更即原地重载 |
| **自动归档检查** | 300 秒 | 终态 SPEC 超阈值则归档 |
| **孤儿清理** | 600 秒 | 回收残留 worktree / autostash |
| **全量扫描** | `schedule.poll_interval_minutes`（默认 30 分钟），另在 daemon 启动与 `STATE.md` 变化时触发 | **兜底**：捞监听器漏掉的事件与「没有事件源」的孤儿态 |

全量扫描依次比对全部 SPEC 的状态变化并派发事件，逐条执行恢复动作，即孤儿 `ready` 白名单重派与中断态回退，再跑阻塞检测，内含恢复闭环复查；每轮开始前还会先跑一次悬空 run 清扫。表中除全量扫描外的唤醒源是**精确定向**的，谁变了就处理谁；全量扫描则是**无差别兜底**的，这也决定了它的间隔取值。

#### 为什么兜底扫描是 30 分钟：不是成本问题

实测数据来自 192 个 SPEC 的仓库、137 次全量扫描：**中位 26.7 毫秒**，100 次低于 100 毫秒；仅有两次超过 5 秒，且都不是扫描自身开销，其中一次套了一次远端 `git push`，另一次是 daemon 启动的冷路径。按 30 分钟一次计算，占空比约 **0.0015%**。

所以这个间隔并非由成本决定，而是在「兜底及时性」与「恢复动作的副作用放大半径」之间取的保守值：全量扫描的恢复段会重新评估每个 SPEC 并可能重新派发，一旦恢复判据有缺陷，缩短间隔会成比例放大后果。要缩短等待，应当补事件源，提高扫描频率并非正解。

#### 已知盲区：两类 SPEC 没有「能唤醒自己」的事件源

上面所有唤醒源的前提相同：**变化发生在该 SPEC 自己身上**。依赖满足型与恢复观察项通过型的等待不满足这个前提，只能等下一轮全量扫描，最坏延迟等于全量扫描的间隔。

1. **依赖满足型**：SPEC A 声明 `depends_on: B`，A 因依赖不满足被跳过并出队；之后 B 转入接受态，那是 **B** 的状态变化，不会为 A 产出任何事件。
2. **恢复观察项通过型**：观察项到期复查时，若判定「已恢复推进」则只关闭观察项、不派发；若判据把「登记时 implementing、窗口内回退 ready」误判为已推进，该 SPEC 就静默滞留 `ready`。

这些盲区已有修复跟进。如果你仍观察到 SPEC 长时间停在 `ready` 而槽位空闲，先确认是否落在盲区，再怀疑槽位或预算问题：查看 `.fenix/logs/fenix-harness.log`，若只有依赖未满足或恢复复查通过的记录，且此后长时间没有该 SPEC 的派发记录，就是命中了等待事件源的问题。

#### 相关参数

| 参数 | 默认值 | 作用 |
|------|--------|------|
| `schedule.poll_interval_minutes` | 30 | 兜底全量扫描间隔（热更新） |
| `pm.recovery.followup_check_minutes` | 15 | 自动恢复后的闭环复查窗口 |
| `pm.recovery.ready_stall_threshold_minutes` | 20 | 假就绪滞留判定阈值 |
| `agents.max_concurrent` | 5 | 同时在飞的 Agent run 并发上限（见下节） |

文件监听 2 秒、定时拾取与恢复复查 60 秒、归档 300 秒、孤儿清理 600 秒均为代码常量，不可配置。

状态变化会在约 2 秒内触发派发；若 SPEC 停在 `ready` 且槽位空闲，先确认是不是依赖满足或恢复复查的盲区，再怀疑并发或预算。细节见[全量扫描与恢复韧性](spec/knowledge/domains/dispatch-scheduling/full-scan-resilience.md)。

### 优先级与并发

调度采用**宽松优先级并行**策略：任务 X 可派发当且仅当没有比 X 更重要的活动任务。同一优先级内的任务可并行至 `agents.max_concurrent` 上限；不同优先级也可并发：只要有空闲槽位且没有更重要的活动任务，低优先级 SPEC 无须等所有高优先级 SPEC 完成。已在运行的任务不会被新到的高优先级抢占。

派发队列支持老化：条目等待越久，参与比较的优先级档位逐步放宽，给被高优任务持续挡住的低优任务打开派发窗口。活动任务不参与老化；同档位条目先入队先派发；老化仅内存态，daemon 重启重建队列即从零计时。优先级在 Dashboard 与 `/fenix-status` 中可见，也可以在 Dashboard 的 SPEC 详情行直接调整。

高优先级 SPEC 不阻塞所有低优先级任务，只要还有空闲槽位低优任务也能跑；如果你的 SPEC 等了很久，可以调高它的优先级，或在并发已满时等它老化后自然获得窗口。细节见[优先级并行调度](spec/knowledge/domains/dispatch-scheduling/priority-parallel-scheduler.md)与[派发队列老化](spec/knowledge/domains/dispatch-scheduling/dispatch-queue-aging.md)。

### 三类预算

| 预算 | 配置键 | 行为 | 耗尽后果 |
|------|--------|------|---------|
| **实现尝试预算** | `agents.impl_run_budget` | 每 SPEC 跨修复周期的实现 run 启动次数上限（含首次实现与每轮修复、含单次派发重试 attempt） | `blocked` + 人工告警，不再自动重派 |
| **Token 预算** | `agents.token_budget_millions` | 单 SPEC 累计 input token 预算（单位百万）；累计到 80% 发提醒告警、100% 发升级告警 | 不自动冻结，告警由人工决定处置 |
| **每日运行上限** | `agents.daily_run_limit` | 每日全部 Agent 运行总数上限（0 表示无限） | 当日停止派发 |

另有**不消耗预算的豁免**：判定为基础设施问题即 infra 的验证失败轮不计入验证失败冻结判定，对应验证 run 的预算会退还；对账记录落在 `STATE.md` 中。详见[验证体系](05-verification.md)的「infra 失败预算豁免」。

预算对烧钱失控的约束体现在几处：实现尝试次数封顶后转 `blocked` 等你处理，token 预算到 80% / 100% 发告警但不自动冻结，处置由你决定；每日运行总数到顶后当天不再派发；环境问题导致的失败轮会退款，不占预算。细节见[每 SPEC 实现预算](spec/knowledge/domains/run-resilience/per-spec-impl-budget.md)与[Token 预算治理](spec/knowledge/domains/cost-observability/token-budget-governance.md)。

### 重试、退避与秒挂冷却

失败重试由 `agents.max_retries` 控制，设定失败 Agent run 的最大重试次数。派发锁冲突按 `pm.dispatch_backoff_schedule` 递增退避，默认 `[30, 120, 600]` 秒：派发 implementer 遇到 worktree already active 时依次拉长等待间隔，期间不消耗 attempt 配额；若序列耗尽仍拿不到锁，触发派发停滞信号升级处置。

秒挂冷却针对「刚启动即失败」的 run。这类 run 会进入冷却期，冷却期内 implementer / fast-track / planner-plan / verifier 的再次派发一律跳过；repair 通道不经队列，会在派发前直查同一冷却。这样防止失败、重派、再失败的反抖空转。

**信号死法冷却**：同一 SPEC 连续 3 次以「信号死亡」收场，即进程被信号杀死，例如 Exit 143，且不是人工关停也不是框架主动终止时，进入 600 秒冷却。冷却期间全部 agent 类型的重派一律跳过、不消耗任何预算，到期自动恢复，并落 major 告警，按 15 分钟节流。与秒挂冷却同时命中时取更晚到期者。

worktree 被占用、刚启动就挂或进程被信号杀死时，调度器会主动退避，不会立刻重派烧钱；看到 SPEC 短暂停在 `ready` 不派发，可能是这些冷却在生效，等一会儿或查日志确认。细节见[派发重试记账](spec/knowledge/domains/dispatch-scheduling/dispatch-retry-accounting.md)与[瞬时失败冷却](spec/knowledge/domains/dispatch-scheduling/instant-fail-cooldown-full-lane-gate.md)。

### 瞬断熔断与解封渐进恢复

provider 即 LLM 路由持续报错会触发熔断；熔断的解除走一套渐进恢复态序，也就是「瞬断解封」，并非瞬间完成。

1. **解封保持**，即 hold：解封后先按 `agents.transient_unseal_backoff_base_seconds`，缺省 60 秒，乘以解封次数退避等待，封顶 `agents.transient_unseal_backoff_max_seconds`，缺省 600 秒；
2. **探针观察窗**：只放最高优先级探针，观察窗为 `agents.transient_unseal_probe_window_seconds`，缺省 120 秒，窗内同指纹新故障记账即判探针失败；
3. **错峰放行**：探针通过后按 `agents.transient_unseal_release_stagger_seconds` 的节拍逐个放行积压派发，缺省 30 秒，避免惊群；
4. **稳定开放**：稳定窗 `agents.transient_unseal_stable_window_seconds` 内无新故障，缺省 1800 秒，解封次数随之衰减。

`agents.transient_unseal_*` 各键均可用：把 `backoff_base_seconds` 置 0 可整体禁用该解封节奏，解封到期即全量放行；把 `release_stagger_seconds` 置 0 只取消错峰节拍，保持与探针观察窗仍在。重新熔断时上述中间态全部作废、从头再来。

**排查入口**：SPEC 停在 `ready` 却迟迟不派发、并发槽位空闲时，先查 `.fenix/logs/fenix-harness.log` 是否有解封保持记录，它提示有排队派发被 hold。你遇到的可能是某条 provider 通道还在保持、观察窗或错峰放行中，并非调度或预算问题。

provider 恢复后，积压任务先经探针、再错峰逐步放出，不会瞬间全部涌出；如果你的 SPEC 在这段时间迟迟不派发，先看日志确认是否在解封节奏中，不要盲目重派。细节见[瞬断解封恢复](spec/knowledge/domains/provider-models/transient-unseal-recovery.md)。

### 超时活性监督

`agents.timeout_supervision` 默认启用。run 到达 `run_timeout_seconds` 后并不直接杀，先按一组规则判定：总墙钟达到 `absolute_max_seconds` 或续期已达 `max_extensions` 次则终止；`judge_window` 秒内零 run 事件则直接判停滞终止；否则交给 LLM 判定是否仍在推进，推进中则按 `extension_seconds` 续期，停滞或 judge 不可用则终止留证。

run 超过超时时间后可能仍在续期运行，Dashboard 显示「运行中」不代表卡死；真正停滞的 run 会被终止并留下证据。细节见[超时活性监督](spec/knowledge/domains/run-resilience/timeout-supervision.md)。

### run 止损（run-stall budget）

超时活性监督回答「run 超时后要不要续期」；run 止损补上另一面，即**没到超时、但持续低效空转的 run 要不要提前止损**。相关语义如下：

1. **取消旗标跨 attempt 生效**：run 被取消后，同一槽位的原地重试不会把它复活；未在飞的 run 登记取消同样生效；
2. **原地重试让位**：并行出题的半成品已被隔离并标记丢弃时，重试 run 检测到即主动让位退出，不覆盖新一轮产物；
3. **停滞复合判停**，任一命中即停：观测窗内连续多次出现 ≥120 秒的慢往返，或停滞占比过半且超过窗口分钟数无产物文件进展。命中即写 WIP checkpoint、终止 run，以 error 终态收场并标注停滞止损。

| 配置键 | 默认值 | 作用 |
|--------|--------|------|
| `agents.run_stall_budget_enabled` | `false` | 总开关（缺省关闭，热更新生效） |
| `agents.run_stall_budget_stalls` | `5` | 观测窗内允许的停滞次数 |
| `agents.run_stall_budget_window_minutes` | `10` | 观测窗长度（分钟） |

与超时活性监督的关系：监督是「到期审、可续期」；止损开启后，停滞 run 在观测窗内即被主动终止，不会靠续期无限拖延。

开启 `agents.run_stall_budget_*` 后，长时间空转的 run 会在观测窗内被主动止损并留下 WIP 现场，避免一直烧钱；它默认关闭，需要你按需打开。细节见[run 止损](spec/knowledge/domains/run-resilience/run-stop-loss.md)。

### 草稿人工放行

默认情况下，SPEC 注册为 `drafted` 后自动晋升 `ready` 并立即调度实现。对于重要改动，你可以把草稿晋升切为人工审批，让 SPEC 停留在草稿态供人阅读，确认无误后再放行；如果你更愿意保持全自动，就维持默认值。

**配置开关**：`gates.promote_mode`，默认 `auto`，热更新生效，设置页「审批」页签可调；值语义与 `gates.approve_mode` 一致。

- `auto`，默认值：SPEC 注册后自动晋升 `ready` 并调度；
- `manual`：SPEC 停留 `drafted`，不晋升也不派发，不写 error，这是设计行为而非故障。

**放行方式**，任选其一：

1. **Dashboard 项目页**：对 `drafted` 状态的 SPEC 点击「晋升 ready」菜单项，确认后执行软化、lint 与状态转移；
2. **CLI 命令**：`python3 bin/fenix_cli.py promote <spec> [--project <path>]`，缺省当前目录；
3. **`/fenix-ready` skill**：在 Claude Code 会话中执行 `/fenix-ready <spec>`，先阅读草稿再放行。

**Lint 拦截**：晋升时仍执行完整 lint，覆盖声明形态与 tasks 可解析性；违规时 SPEC 停留 `drafted` 并在 STATE 写入错误明细，可在 Dashboard 或 CLI 反馈中查看。修正后重新晋升。把 `promote_mode` 从 `manual` 改回 `auto` 后，下一次兜底扫描的恢复段会自动晋升停留 `drafted` 的存量 SPEC，无需逐个手动操作。

重要改动你可以先审草稿再放行，不会被自动派发；切回自动后存量草稿不会遗漏，会在下一轮兜底扫描被自动晋升。细节见[草稿晋升门](spec/knowledge/domains/spec-lifecycle/draft-promotion-gate.md)与[手工作业晋升](spec/knowledge/domains/spec-lifecycle/manual-spec-promotion.md)。

### SPEC 手工激活（待激活）

定时拾取，即 `start_after` 取 ISO8601 时间，能表达「某个绝对时间点之后拾取」，但缺少「永不到期、等人发话才拾取」这一档。`start_after` 取值域为此新增了哨兵值 `manual`。

`start_after: manual` 的 SPEC **永不到期**，不会被调度器拾取，须人工激活后方可进入调度。它与定时拾取、冻结同属「有意等待」语义，不写 error、不翻状态、不触发告警巡检。`depends_on` 的调度语义不变，仅在列表展示依赖标记。是否拦晋升由 `gates.start_after_scope` 决定，见[配置参考](../reference/09-config.md#gates)：

| 档位 | 行为 |
|------|------|
| `dispatch`，默认 | 只拦实现派发：待激活 SPEC 照常晋升并起评审，评审通过后停在 `ready`，不派发实现直到人工激活 |
| `full` | 同时按住晋升与评审：待激活 SPEC 停留 `drafted`，晋升与评审一并等到人工激活 |

无论哪档，**「不自动实现」的保证恒成立**，`ready + manual` 恒不派发。

激活入口如下。

| 入口 | 操作 |
|------|------|
| Dashboard「修改状态」弹窗 | 调度小节「激活（立即调度）」按钮（双向：亦可「设为待激活」） |
| CLI | `python3 bin/fenix_cli.py activate <spec> [--project <path>]` |
| `/fenix-new` | 执行时机第三档「手工激活」（注册时写 `start_after: "manual"`） |
| evo 同意立项 | 「同意立项」弹窗执行时刻三档中的「手工激活」 |
| `/fenix-ready` | 放行时可选手工激活（该 skill 位于 `~/.claude/skills/fenix-ready/`，仓库外独立维护；如果你的环境尚未提供该选项，需要手工补做） |

激活动作把 `start_after` 由 `manual` 置为空并即时唤醒派发，daemon 通常 1 秒内拾取。成功响应，即 API 200 或 CLI exit 0，只代表 `start_after` 已成功置空；若即时唤醒信号写出失败，响应会携带 `warning`，说明已激活但将由下次兜底扫描派发，缺省不超过 30 分钟，即 `schedule.poll_interval_minutes`，前端与 CLI 据此展示文案，不会无条件宣称「立即恢复调度」。长期停机后残留的唤醒信号在恢复时会被回收，不会引发一轮集中派发。

想好但暂时不想跑的 SPEC 可以设为待激活，它不会自己进入实现；激活后若即时唤醒没写成功，你会看到明确 warning，知道它最迟会在下一轮兜底扫描被派发。细节见[SPEC 手工激活](spec/knowledge/domains/spec-lifecycle/spec-manual-activation.md)与[调度唤醒信号](spec/knowledge/domains/dispatch-scheduling/scheduling-kick-signal.md)。

### SPEC 方案评审门禁

在草稿晋升链，即软化加 lint 之后、进入 `ready` 之前，还有**方案级评审**：由独立的 `spec-review` Agent 阅读 SPEC 的 `proposal.md` / `design.md` / `tasks.md`，对方案的**目的适配性**（goal-fit）、**漏洞**（hole）与**回归风险**（regression）做单轮只读判断，把方向性风险挡在实现之前。机械 lint 只管「声明路径长什么样」，方案评审管「这条路走不走得通」。

**评审触发条件**：默认 `gates.spec_review_mode: auto`，全部 SPEC 在草稿晋升时进入评审；仅当以下条件全部命中时才跳过评审直通 `ready`：

1. `mode == fast-track`，即 `.spec.yaml` 执行模式；
2. 能力目录数 ≤ 1；
3. 交付物声明条目数 ≤ 3；
4. **名称非 `evo-` 前缀**。

`evo-` 前缀是**硬否决项**：自进化批量产出的 SPEC 即使同时满足前三项也必须评审，因为缺少人工方案背书。字段缺失时保守取「不跳过」，判据判错时偏向多评审而非漏审。`gates.spec_review_mode: never` 时跳过全部评审，这是整体逃生门，见[配置参考](../reference/09-config.md#gates)。`start_after` 未到期的 SPEC 是否进入评审由 `gates.start_after_scope` 决定：`dispatch` 档为默认，定时或待激活 SPEC 照常进入评审，提前拿到评审结论，实现等到期；`full` 档下停留 `drafted`，到期或激活才晋升并评审。

评审结论及其去向如下。

| 结论 | 含义 | 去向 |
|------|------|------|
| `approved` | 方案可行且无改动 | `ready` |
| `repaired` | 方案可行且评审者已就地修补可修补漏洞 | `ready`，改动留在 git 工作区，可经 `git diff` 审计 |
| `rejected` | 存在方向性风险或致命漏洞 | 冻结转人工，`frozen: true` 加人工升级告警；error 内嵌 `spec-review-rejected:` 标识，见[生命周期](../getting-started/03-lifecycle.md#blocked-的两种语义) |

**故障与否决严格区分**：评审 run 自身没跑成，例如非零退出、结果文件缺失或为空、写入越界，**不计入否决**；重试累计上限 3 次，即首次加最多 2 次重试，耗尽后冻结转人工，error 内嵌 `spec-review-incomplete:` 标识。二者在 Dashboard 上一眼可分：`rejected` 需要人工读方案并裁决，`incomplete` 需要人工看评审器为什么没跑成。

评审相关冻结的人工恢复路径如下。

| 路径 | 适用范围 | 行为 |
|------|------|------|
| 解冻 | 冻结评审 `blocked` 的唯一恢复路径 | Dashboard 或 CLI 解冻会解析「原状态 reviewing」→ 恢复 `reviewing` → 自动重新派发评审，评审记录已在冻结时清空 |
| `blocked → reviewing`，重新评审 | 仅对 error 前缀为 `spec-review-*` **且未冻结**的历史 `blocked` 条目开放 | 入口在 Dashboard 项目页「重新评审」菜单项与 CLI `review` 命令；冻结条目在此路径被拒并提示 `SPEC 已冻结`，见[生命周期](../getting-started/03-lifecycle.md#评审类冻结的恢复解冻而非-re_review)；其余 `blocked`，即熔断、合并失败或人工冻结，不开放，以免一次误操作把因熔断停下的 SPEC 重新推入自动链 |
| `blocked → ready`，担责放行 | 保留既有语义 | 人工裁决后直接放行进入调度 |

评审期间 SPEC 处于 `reviewing` 中断态。daemon 重启会自动回退 `drafted` 重走晋升链，评审者已修补的内容会被基于改进后的方案再评一次。

大改动或自进化产出的 `evo-` SPEC 在实现前会先被独立评审一轮；`rejected` 与 `incomplete` 都转人工但含义不同：前者要你读方案做裁决，后者是评审器没跑成，按评审冻结的恢复路径解冻或重新评审即可。细节见[SPEC 方案评审门禁](spec/knowledge/domains/spec-lifecycle/spec-review-gate.md)。

### merge 修复通道与熔断

合并失败按指数退避重试，`pm.push.retry_backoff_seconds` 默认 `[300, 900]`；连续失败达到 `merge_breaker_threshold` 后，自动 merge 被阻断并转人工处置，产生 critical 级的 `merge_streak` 困境信号，该阈值复用 `agents.merge_breaker_threshold`，默认 2。落到体感上：同一 SPEC 连续 merge 失败几次就会停止自动重试并发出红色告警，提示你去检查 git 冲突根因，框架不会继续盲目重试。

自动合并连续失败会停下来等你处理冲突，不会无限重试；收到 `merge_streak` 告警时去检查 git 冲突根因，解决后再放行。细节见[merge 熔断](spec/knowledge/domains/worktree-vc/merge-circuit-breaker.md)。

### SPEC 并发在飞守卫

方案评审与实现同时在跑时，框架用一组守卫防止互相踩踏。

| 守卫 | 行为 |
|------|------|
| 评审收尾不打回实现中 SPEC | 评审结论落地时若 SPEC 已被推进到 `implementing` / `implemented` / `testing`，跳过回退动作，评审结果留痕并在 STATE 登记被跳过的评审结果（状态与结果路径），只清评审 run 字段 |
| 实现派发前查在飞评审 | 派发实现前依次探测进程表、评审流文件、活跃评审注册表的排队条目，陈旧记录与探测异常一律放行；命中时该条目保留队列、不消耗派发 attempt，等评审先收尾 |
| 实现合并收尾补记转移 | 实现合并收尾发现 SPEC 仍停在 `ready`，即评审收尾晚了半步的窗口时，先补记 `ready → implementing` 转移再推 `implemented`，保证状态轨迹完整可审计 |

评审与实现同时在跑时不会互相覆盖状态或重复消耗派发次数；如果评审晚到，结果会留痕，不会把已经开始的实现打回去。细节见[SPEC 并发治理](spec/knowledge/domains/spec-lifecycle/spec-concurrency-governance.md)。

### fix 族谱收敛

`fix-` 前缀的修复分支可以递归派生，如 `fix-x` → `fix-fix-x` → …，但受深度与宽度双重上限约束，`pm.family.max_depth` 默认 3、`max_width` 默认 2。越界时自动创建被中止，并触发 `family_explosion` 信号转人工。这条规则防住「修不好的 fix 无限派生」：层层失败最终升级人工处置，不再继续烧钱。

修复链不会无限套娃烧钱；如果同一问题反复修不好，你会看到 `family_explosion` 信号，需要人工介入处理根因。细节见[fix 族谱收敛](spec/knowledge/domains/code-fix-lane/fix-family-convergence-governor.md)。

### 告警分级流向

困境信号按严重度走不同路径。

- `critical` / `major` → 唤起 Administrator；处置成功则自动闭环；处置失败进入升级处置链，由 Arbiter 复现裁决；Arbiter 裁决成立则自动闭环；裁决失败或配额耗尽升级人工告警 → Dashboard 红色横幅 + 运维记录。
- `minor` / `auto-resolve` → 自动解决 → Dashboard 红色横幅 + 运维记录。

各信号的严重度与含义如下。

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

为防止同一信号反复唤起烧钱，Administrator 的唤起有冷却期，配置键 `admin.escalation_cooldown_minutes` 默认 60 分钟。告警的检测逻辑、生命周期闭环与降噪机制见[告警系统](#告警系统自愈无法覆盖时升级人工)。

不同严重度走不同处置链，并非所有信号都会叫 Administrator；同一信号的重复唤起受冷却期限制，你主要需要关注红色横幅与运维记录页里升级到人工的条目。

### 验证失败全部归因环境时的人工裁决

当验证失败被 judge 裁决「全部归因环境、无产品 bug」且没有人工放行记录时，框架会拦住 `verified` 并**首次命中即停下等你裁决**，因为环境不变时反复重验不会产生新信息。SPEC 停在 `implemented`，告警携带以下裁决选项：

| 选项 | 语义 |
|------|------|
| `grant_env_exemption`（授予 env 豁免） | 确认失败确属环境且不可修复：记录放行决定并重置验证重跑 |
| `manual_fixed_reverify`（人工已修复·重置验证重跑） | 人工已修复环境：清场景与验证计数器后重置验证重跑，下一轮按真实结果裁决 |
| `abandon`（撤销丢弃） | 放弃该 SPEC（软删除归档，留处置痕，不可自动恢复） |

授予豁免后，重验再次被判为全环境问题时，框架会查到这条新鲜的放行记录并以它为依据放行到 `verified`，验证报告里会带上处置回链，记录放行人选择与审计文本。没有放行记录则永远不会落 `verified`：豁免不能自我批准。同一次升级也会唤起 Administrator 自动核查验证环境，与你的人工裁决竞争时以「同 SPEC 最近一条放行记录」为准，留痕完整可审计。

验证失败全被判成环境问题时，框架不会自动放行，也不会无限重验；SPEC 会停在 `implemented`，你根据告警里的选项决定授予豁免、修复环境后重验，还是放弃该 SPEC。细节见[裁决 env 豁免与 admin 升级链握手](spec/knowledge/domains/verdict-adjudication/verdict-env-exemption-handshake.md)与[inconclusive 循环升级](spec/knowledge/domains/verdict-adjudication/inconclusive-loop-escalation.md)。

### 相关文档

- [配置参考](../reference/09-config.md) — 上述全部键的默认值、范围与生效方式
- [Dashboard 操作手册](08-dashboard.md) — 告警横幅与处置入口
- [文件与数据地图](../reference/10-artifacts.md) — `admin_alerts.json` 等告警记录位置
- [安全与隐私](17-safety-privacy.md) — 防自批设计底线、数据落盘敏感面与外部调用边界
- [验证体系](05-verification.md) — 验证流水线、场景冻结与 infra 失败预算豁免
- [生命周期](../getting-started/03-lifecycle.md) — 状态机、冻结语义与恢复入口
