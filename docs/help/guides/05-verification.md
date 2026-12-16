# 验证体系

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本页说明验证流水线各阶段与产物、verdict 分类及流向，并覆盖场景冻结与跨轮复用、env 豁免握手和 fastlane 轻量通道，以及 judge 门禁治理和 SPEC 在验证环节卡住时的排查入口。

## 三步流水线

![验证流水线分规划、执行、裁决三列：规划列产出场景清单，执行列产出 report.json，裁决列产出 verdict 四分类（pass、fail 且报告完整、blocked-env、inconclusive）；证据链（截图、断言归因、分类）贯穿三列，裁决列以高亮标出作为门禁](../diagrams/verify-pipeline.svg)

整条流水线由框架编排，分为规划、执行与裁决。规划阶段读取 verify.yaml 契约，生成 test_scenarios.json 场景清单。执行阶段依次完成准备构建、启动被测实例、把场景地址统一指向本次实例，再逐场景执行取证，取证形式包括截图、命令输出与 HTTP 响应体，最后产出验证报告 report.json。裁决阶段做门禁判定，先核应用可达性与报告完整性，再给出 verified 或 bug-found 的结论。出题时机上，SPEC 进入 `ready` 时框架即**并行触发**场景规划，即并行出题，与实现车道并行在飞，产物标记 `parallel_plan.json`；它并非等 `implemented` 之后才串行出题，实现收工时场景清单往往已就绪。

## verify.yaml 契约

`<项目根>/.fenix/verify.yaml` 随仓库提交，把如何构建、如何启动以及何时算就绪写成声明；验证流水线在每轮验证前依次执行这些声明：

```yaml
# 可选：构建步骤，保证被服务产物包含最新合并实现
# （先装依赖再构建：package.json 新增依赖时主树 node_modules 会落后一拍）
prepare:
  - run: npm install --no-audit --no-fund
    cwd: core/dashboard/static
  - run: npm run build
    cwd: core/dashboard/static

# 可选：被测实例启动方式（缺省回退 config commands.start）
serve:
  kind: static                  # static=内置静态服务器；command=长驻服务命令
  root: core/dashboard/static

# 可选：就绪探针（缺省探根路径、期望 200、等待 60 秒）
ready:
  url: /#/overview
  expect: 200
  timeout: 60
```

**BASE_URL 铁律**：验证场景的 URL 由框架**全量改写**到本次被测实例地址。无论 planner 生成什么地址，场景一律打「新鲜构建的实例」，从根上杜绝「测到陈旧产物」。

被测实例在哪里构建由 `static_scope` 决定。默认值 `main` 在主树构建并起被测实例；改为 `worktree` 则在专用 serving worktree 内构建服务，与主树完全隔离。

契约缺口的预检、serve 一致性检查与起草规则，维护者视角见[验证契约前置预检](../../../spec/knowledge/domains/verify-pipeline/verify-contract-preflight.md)。

## 多形态验证

验证并非只有浏览器形态。场景按交付物形态选择 `kind`，这是场景级字段，缺省 `web`；各形态由对应的 runner 执行，分工如下：

| kind | 适用交付物 | 场景步骤 | 断言形态 |
|------|------------|----------|----------|
| **web** | 页面 / 交互 / 视觉 | `navigate` / `click` / `type` 等 DOM 步骤 | 元素存在性、交互可用性、内容正确性、布局完整性（Playwright） |
| **cli** | 命令 / 脚本 / 落盘 | `run`（command/cwd/env/stdin/timeout） | `exit_code` / `file_exists` / `output_match` / `file_content` / `json_output` / `dir_contains` |
| **api** | HTTP 端点 | `http_request` / `sse_connect` | `status_code` / `json_path` / `response_header` / `body_contains` / `json_schema` / `latency_under` / `sse_event_*` |

选择 kind 时，页面或交互交付对应 `web`，HTTP 端点交付对应 `api`，命令或脚本交付对应 `cli`；混合交付按交付物拆分场景并各自指定 kind，跨 kind 的数据先后用 `depends_on` 串接。**不要再用 web 场景 navigate 到端点 `text_contains` 断 JSON 文本凑合**。单场景内不混排步骤类型。各 kind 的步骤与断言词表是关联词表的权威源，详见[多形态场景模型](../../../spec/knowledge/domains/verify-pipeline/multi-kind-scenario-model.md)。

分层的语义跨 kind 统一。第 1/3 层断言失败一定是 Bug；第 4 层断言如 `latency_under` 失败只算 warning，需结合上下文判断；CLI/API 没有第 2 层，因为交互可用性是 DOM 概念。

CLI 与 API 另有特异规则。cli 的非零退出码不判步骤失败，这是错误路径测试的正常预期，由 `exit_code` 断言仲裁；`run` 步骤自动注入 `FENIX_VERIFY_BASE_URL` / `FENIX_VERIFY_PORT`，框架值优先。api 用 `as` 命名响应，断言通过 `response` 字段引用，缺省引用最近一次响应；`http_request` / `sse_connect` 的 URL origin 由框架全量改写，路径保留。两者的证据形态为命令输出与 HTTP 响应体，**无截图属合法形态**，同样遵守 64KB 截断纪律；CLI/API 场景报告的 `screenshots` / `visual_results` 恒为空列表。

**纯 CLI 交付不需要 serve**。契约形态由场景集自动反推：纯 `cli` 场景集跳过 serve/ready，也不回退 `commands.start`；含 web/api 场景则 serve 必须有效，或以 `commands.start` 兜底，缺失时验收报错打回 plan。

## 场景冻结与跨轮复用

验证场景清单 `test_scenarios.json` 由 planner **只设计一次**，验收通过即冻结，写入 `.fenix/verify-progress/<spec>/test_scenarios.json`。**此后无论重入验证多少次，无论是打回重验、修复轮还是重试，都直接复用冻结场景，绝不重新出题**。这样规定有两方面原因：planner 单轮设计成本在小时级/千万 token 级，只应支付一次；更关键的是「同一把尺子量到底」，修复是否有效，衡量的始终是同一组标准。

冻结集的变更只经以下通道发生。

1. **admin 裁决**：冻结文件损坏，或修复新增了可交互元素导致覆盖缺口时，框架不自动重排，转而升级「场景计划争议」呼叫 admin 处置，由 admin 扩展场景或声明纯展示；
2. **人工重置**：删除冻结文件即批准重新出题，下一轮验证走完整 planner 设计流程；
3. **契约版本迁移**，自动执行：冻结集条目带 `contract_version` 版本戳，当前为 v2，要求 web 场景必含 `navigate` 步骤。低版本旧集加载时由框架自动迁移，以被测实例地址合成缺失的 `navigate` 步骤插入首位，迁移后写回盖新版本戳；无法合成时该场景转待重排，全部过时则回落重新出题，全程无需人工干预。

冻结、迁移与旧集补救细节见[验证场景冻结](../../../spec/knowledge/domains/verify-pipeline/verify-scenario-freeze.md)与[冻结场景结构迁移](../../../spec/knowledge/domains/verify-pipeline/frozen-scenario-schema-migration.md)。

### 并行出题与 parallel_plan.json

出题也可以并行，即多路场景规划并行设计。并行进度与仲裁记录在 `.fenix/verify-progress/<spec>/parallel_plan.json`，条目状态机为 dispatched → completed / failed / cancelled / frozen，全部落定后收敛为 consumed。某一路失败时其半成品会被隔离：场景文件改名 `.parallel-discarded` 并打 discarded 标记，让位后续重试，残缺场景集不会被当成冻结集消费。设计细节见[并行场景规划](../../../spec/knowledge/domains/verify-pipeline/parallel-scenario-planning.md)。

## verdict 四分类与证据链

门禁判定 `verified` 前先按下表对证据分类：

| 类别 | 含义 | 流向 |
|------|------|------|
| **pass** | 场景全部通过 | → verified → done |
| **fail + 报告完整** | 场景失败且验证报告有证据 | → bug-found（修复循环） |
| **blocked-env** | 环境不可达/构建失败（非产品缺陷） | → 不判 bug-found，走两级豁免握手：级一判据（judge 前全批 blocked-env）判 inconclusive 进自动重验；级二判据（judge 后断言归因全 env）在 judge 采纳前拦截、不落 verified（首次命中即升级停车等人工）；豁免放行以 admin 授予的 STATE 豁免为生效源 |
| **inconclusive** | 证据不足（全批 blocked-env 或断言归因全 env 的重验轮） | → 自动回 implemented 重派新 attempt；重验计数达 `verify_engine.inconclusive_max_attempts`（缺省 2）或升级阈值 `verify_engine.inconclusive_escalate_attempts`（缺省 4）即写 `inconclusive_loop` SIGNAL 呼 admin 后停等人工（失败签名与上一轮相同时不等计数提前升级） |

> 关键防伪机制：**构建失败/环境不可达绝不判 bug-found**，防止「验证没能发生」被当成「验证发现了缺陷」→ 派生伪 fix → 修复级联空烧 token。

各判定类别的证据口径见[verdict 证据分类](../../../spec/knowledge/domains/verdict-adjudication/verdict-evidence-taxonomy.md)与[裁决结果完整性](../../../spec/knowledge/domains/verdict-adjudication/verdict-result-integrity.md)。

## env 豁免与 admin 握手

如果验证连续多轮「没有产品缺陷却停在 testing」，SPEC 反复回到 implemented 重派新验证轮，或收到「inconclusive 循环」升级告警要求人工处置，通常是环境类失败触发了豁免机制。环境类失败指 blocked-env 与证据不足，对应的豁免防线分两级。

级一在 judge 之前生效。整批场景全部 blocked-env 且无任何 fail/error 时，本轮不出 verdict，记为 inconclusive 并回 implemented 重派新验证 attempt。级一与级二共享同一重验计数：计数未达上限前静默重派，上限由 `verify_engine.inconclusive_max_attempts` 设定，缺省 2；计数达上限、达到升级阈值 `verify_engine.inconclusive_escalate_attempts`，缺省 4，或失败签名与上一轮相同即无新信息时提前升级，写入 inconclusive_loop 信号并暂停自动重验。

级二在 judge 之后、结论采纳前做归因断言。无 product-bug / test-defect 归因、无 flaky 或未知归因，且存在按断言级归类为 env 的归因时，框架**拦截 verified 并首次命中立即升级停车**，写 inconclusive_loop 信号呼叫人工，不再自动重验；人工可选授予环境豁免、修订场景后重验、人工修环境后重验或放弃。断言不满足，含 flaky 归因的情况，则结论照常生效。

对 inconclusive 循环的豁免放行以 admin 授予的 spec 级 STATE 豁免，即环境豁免清单，为生效源；清单覆盖全部 env 失败场景即放行。无 STATE 豁免时回退查 AdminStore 的 DISPOSITION 存量放行记录，且须过握手时效校验：放行记录的创建时间必须晚于本轮 inconclusive_loop 信号，陈旧的放行不复用。放行被采纳后，本轮 report.json 会写入 `admin_disposition_backlink` 回链，记录信号类型、处置 id 与动作摘要，供审计对账。

遇到「verified 卡在 implemented 反复重验」时，通常并非死循环。先查 `.fenix/verify-progress/<spec>/` 下的 inconclusive_loop 信号与对应 admin 处置记录；有效放行落地后，下一轮验证即正常推进。

完整握手规则、时效与回退边界见[裁决 env 豁免与 admin 升级链握手](../../../spec/knowledge/domains/verdict-adjudication/verdict-env-exemption-handshake.md)与[inconclusive 循环升级](../../../spec/knowledge/domains/verdict-adjudication/inconclusive-loop-escalation.md)。

## 验证报告与修复循环

验证产物集中在 `.fenix/verify-progress/<spec>/` 下。report.json 的 summary 记录总场景数，以及通过、失败、警告与错误的数量；scenarios 记录每个场景的 kind、判定、失败信息与证据，web 场景的证据是截图，CLI/API 场景的证据是命令输出与 HTTP 响应体。verification-report.md 则以 Markdown 形式汇总缺陷根因。

验证失败后 SPEC 进入 `bug-found`，派生 fix 分支修复后再重新验证。修复循环有三轮熔断：同一缺陷连续 3 轮验证失败即自动 blocked 转人工，防止在修不好的缺陷上无限烧钱。冻结落地前还有**在飞修复互斥检查**，按 spec 检查 impl 车道的 bug-found 打回链 impl run 与 code-fix 车道的 fastlane run 是否仍有在飞修复 run，判活依据是活子进程树与 worktree 活跃状态。任一在飞则本扫描周期**顺延落地**，留痕「升级冻结顺延」并累计 spec 级顺延轮次，STATE 中记录顺延轮数，在飞子进程不被击杀；连续顺延 ≥2 个扫描周期仍在飞才强制落地，并在冻结 error 中注明「在飞修复等待超限（顺延 N 轮）」。在飞 run 到达终态后，下一扫描周期恢复照常判定：失败或超时则冻结正常落地，成功则验证结果刷新失败面、闸门按新结果自然消解。顺延计数在冻结落地与验证通过落定时清零，超限落地也算冻结落地。

报告结构与字段口径见[验证报告](../../../spec/knowledge/domains/verify-pipeline/verification-report.md)。

## fastlane 小缺陷轻量通道

如果验证只挂了 1 个场景，修复很快合并且只重验少数场景，没有走「整轮重验」，这是 fastlane 在起作用。机制上，小缺陷允许 code-fix 在主树直接修复加子集重验，跳过完整流水线。准入需同时满足以下条件：

1. 失败场景数 = 1；
2. judge 归因影响面 ≤ 3 个文件，影响面清单不可读时保守回落整轮；
3. 无争议 findings 标记，该检测宁宽勿误，缺失按无争议处理。

重验范围 = 失败场景 ∪ 其 `depends_on` 前置链 ∪ 下游受影响链，前后两段链都递归展开；未实跑的场景沿用上一轮结论并标注来源。fastlane 连续失败 2 次即回落整轮验证，防止在小通道里反复打转。每次准入/回落判定记录在 `.fenix/verify-progress/<spec>/fastlane_decision.json`。fastlane 只豁免整轮验证，**不豁免 code-review 与交付物门禁**，其失败同样计入验证失败轮数。

子集重验的执行根必须包含修复。修复落在 fastlane 修复分支上，子集重验若跑在主树就会永远看不到修复，形成结构性空转。因此本轮存在已受理修复，即 code-fix run 成功，且修复分支可见时，纯 web/api 集与 cli 快照的子集重验执行根改指向**修复分支构建实例**：被测实例在修复 worktree 内构建并探活，修复 worktree 的清理延迟到重验终态之后，以保证重验窗口内实例可达；cli 子集的快照基线同步改从修复分支 tip 切。修复分支在场但实例供给失败，例如契约缺失或构建失败时，重验按主树执行，由下方「受理重验空转」止损兜底。

子集重验失败时先对账「修复分支合回状态 vs 执行根可见性」，用 `git merge-base --is-ancestor` 判断。分支在册、修复未合回且本轮执行根未包含修复，例如修复 worktree 被外部清理时，判为「受理重验空转」：本轮重验结论不构成对修复的裁决，**不追加失败台账条目，不计入升级闸门连败计数，也不触发升级冻结**，记诊断信号后顺延，信号写在 `fastlane_decision.json`，stage 为 `reverify-idle-deferred`，SPEC 滞留 bug-found 由周期扫描重新判定。修复在执行根可见且仍失败，则照常计数升级。

准入、子集重验与空转止损规则见[轻微缺陷快车道](../../../spec/knowledge/domains/code-fix-lane/minor-defect-fastlane.md)。

## judge 门禁治理与 verdict 缓存

SPEC 弹出 `judge_rerun_cap` 人工升级，或被 blocked 并提示 judge 重裁决超限，说明 judge 重裁决的预算治理在起作用。judge 重裁决同时受轮内与 spec 级两方面的预算约束。

一轮验证里真实派发 judge 至多 2 次，超出即停派并升级人工；证据扩充每轮至多 1 次且不计入真实派发，命中 fast-track 复用既有 verdict 的也不重复计数。spec 级预算覆盖整个 SPEC 生命周期，judge 重裁决最多 5 次，超限 SPEC 转为 blocked 转人工；计数到达上限即冻结，不因重启清零。

verdict 缓存按指纹持久化 judge 结论，落在 `.fenix/verify-progress/<spec>/verdict_cache.json`；修复轮命中同一指纹时直接注入既有结论并裁剪重验范围，PASS 结论同样入缓存。缓存写失败不影响流程。

预算与裁决治理细节见[裁决重跑治理](../../../spec/knowledge/domains/verdict-adjudication/judge-rerun-governance.md)与[verdict 缓存重验](../../../spec/knowledge/domains/verdict-adjudication/verdict-cache-reverify.md)。

## 伪失败防线

伪失败是验证链最大的 token 浪费源。Fenix 为此设置了下表所列的防线：

| 防线 | 说明 |
|------|------|
| 应用可达性门禁 | 应用不可达且场景全失败 → 不判 verified（防止陈旧产物骗过） |
| 报告完整性门禁 | 报告缺失/场景结果缺失 → 阻止推进 bug-found |
| blocked-env 不判 bug | 构建/环境问题不触发修复级联 |
| BASE_URL 重写 | 场景永远打新鲜实例 |
| 就绪探针 | 实例可用后才开始跑场景 |
| 迟到 verifier 结果丢弃 | SPEC 已不在 testing 时收到的验证结果直接丢弃、不覆写终态（bug-found / verified / 进程失败三分支一致）；verified 落定时同时摘除队列并取消在飞验证 run，避免过期结果串到下一轮 |
| 逐测超时门 | pytest 单用例硬门：全局单用例 10 秒 signal 硬限（`pytest.ini` 机读判定超时信息）；确需更长须在 tests/timeout-allowlist.yaml 做 timeout-allowlist 豁免登记（nodeid + timeout_seconds + reason 三字段，由超时门测试机械校验；全局阈值无放宽配置） |

相关防线细节见[验证环境健全性门禁](../../../spec/knowledge/domains/verify-pipeline/verify-environment-sanity-gate.md)与[迟到验证结果终态丢弃守卫](../../../spec/knowledge/domains/verify-pipeline/verify-late-result-terminal-guard.md)。

## infra 失败预算豁免

如果验证多轮因基础设施问题失败，例如构建环境、依赖安装或端口占用，但 SPEC 没有像产品缺陷那样被三轮熔断冻结，也未重复扣减 run 预算，这是 infra 失败预算豁免在起作用。判定为 infra 的验证失败轮不计入三轮熔断的冻结判定，冻结计数只在验证 PASS 时归零；对应验证 run 的预算按幂等退款，同一 run 不重复退。冻结判定落地前另有在飞修复互斥检查：impl 车道的 bug-found 打回链 impl run 与 code-fix 车道的 fastlane run 任一在飞，本扫描周期即顺延落地，连续顺延 ≥2 周期则强制落地并带「等待超限」标注，详见「验证报告与修复循环」一节。infra 轮本就不进冻结计数，顺延语义不改变 infra 豁免口径。STATE.md 中可见 infra 失败次数、不参与冻结的 infra 轮数与退款幂等清单等观测字段。预算口径详见 [调度与治理规则](07-governance-safeguards.md) 的「三类预算」一节，廉价重试车道见[验证准备失败 infra-retry](../../../spec/knowledge/domains/verify-pipeline/verify-infra-retry.md)。

## 集成验证

机械验证是 zero-LLM 的纯断言，证明不了「功能在真实 Windows 工位上按预期工作」。集成验证在 SPEC 生命周期内追加**真实工位轮次**：每个验证轮独占 playgroup 容器工位，端点名形如 `iv-<spec>-<轮次>`，轮终销毁，多轮并行互不共享；由 LLM agent 车道按集成场景清单逐项实际操作 Windows，使用 `playgroup exec/drive`，场景判词、操作 JSONL 留痕与进度全程可查。

SPEC 目录的 `.spec.yaml` 写 `integration_verify: true` 即申请集成验证；该字段仅接受布尔，非法值在 drafted→ready 提升预检报错，未声明的 SPEC 行为与现状完全一致。声明的 SPEC 机械验证全部通过后**不直接落 done**：SPEC 自动迁移 `verified → integrating` 并发起第一轮集成验证。

轮次生命周期独立于 SPEC 状态，为 `running → passed | failed | stopped`，台账落 `.fenix/iv/<spec>/<轮次>.json`。gate 语义由 SPEC 当前状态决定：

- SPEC 处于 `integrating` 时的活跃轮是 **gate 轮**。全部场景判词 pass 且容器销毁完成后，SPEC 恢复既有通过后流转，done 判定与 push 流程不受影响；存在 fail 判词则 SPEC 迁移 `bug-found` 回退实现侧修复车道，修复闭环重验后自动发起新一轮，done 在修复闭环期间不可达。
- 轮被终止，无论是用户从弹窗停止还是 agent 会话超时，**不判失败**：SPEC 停留 `integrating`、done 持续阻塞，从弹窗页脚「重新发起集成验证」恢复，触发来源记为「用户重发」，该轮为 gate 轮。
- done/pushed SPEC 可从详情页手动触发**追加轮**：不影响既有 done 结论与历史轮次，结果仅作为追加记录呈现在时间轴；追加轮不是 gate 轮，失败也不回退状态。

集成场景清单优先取 SPEC tasks/design 内「集成场景」小节的声明；未声明时按交付物冒烟清单执行，并在弹窗 meta 条注明来源。单场景失败重试至上限后判 fail 并记录失败原因。工位缺席即 playgroup 探测未命中时，轮次立即以 infra 失败落账，原因为工位未安装，不创建容器也不影响其余车道。时间轴节点、轮次弹窗与 VNC 实况等观察面见 [Dashboard 操作手册](08-dashboard.md)。

## 验证结果查看入口

| 入口 | 位置 |
|------|------|
| Dashboard | SPEC 详情页的「验证报告」页签 |
| CLI | `/fenix-process <spec-name>` → 验证报告 |
| 文件 | `.fenix/verify-progress/<spec>/report.json`、`verification-report.md`、`screenshots/`（web 失败截图；CLI/API 证据在报告断言明细） |

![SPEC 详情页的 Scenario results 页签：每个场景的断言、步骤与证据（英文界面）](../images/01-spec-scenarios.png)

## 相关文档

- [生命周期与状态机](../getting-started/03-lifecycle.md) — verified/bug-found 转移与逃生门
- [调度与治理规则](07-governance-safeguards.md) — 修复循环三轮熔断
- [文件与数据地图](../reference/10-artifacts.md) — verify-progress 目录结构
- [故障排查](../runbooks/12-faq.md) — 验证反复失败怎么办
