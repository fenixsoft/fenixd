# 工作原理

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本页解释 Fenix 如何把需求从想法一路推进到推送，按执行模式对照各条路线的适用场景，并盘点仍然只有你能做的决定。本文档集的示例贯穿使用虚构应用「团队书签墙」：成员在内网页上提交链接、标题和标签，列表按标签筛选，重复链接会被拒绝。

## 闭环四步

![Fenix 闭环与打回环：上方并排的入口标签分别是一句想法、一份 SPEC，以及一个 worktree 与一份报告；主流程依次经过需求与设计阶段，再进入实现与验证，随后到达推送节点，推送由 /fenix-approve 人工审批；验证不通过时沿打回环返回实现；底部产物带列出各阶段产物 proposal/design/tasks、实现分支与验证报告。](../diagrams/loop-four-steps.svg)

你只需要把需求交给 `/fenix-new`，剩下的阶段由框架接力：**需求**阶段把一句话澄清成 proposal、design 与 tasks.md；**设计**阶段确定方案与验收方式，涉及界面时可以先出原型确认；**实现**阶段在独立 worktree 里写代码并合并回主树；**验证**阶段启动被测实例、逐条执行场景并由门禁裁决。全部通过后 SPEC 停在 `done`，等你用 `/fenix-approve` 审批推送；任何阶段发现缺陷，都会沿打回环回到实现重做。

以团队书签墙为例，一句「给书签墙加上按标签筛选」会走完全部阶段：先澄清筛选交互与验收口径，再实现接口与页面，最后由验证场景证明按标签筛选确实生效。

日常调度靠文件变化唤醒，通常几秒内响应；另有兜底全量扫描防止漏事件，调度节拍与成本实测见[调度与治理规则](../guides/07-governance-safeguards.md#调度节拍spec-何时被唤醒)。

## 按模式选择路线

[README 的路由表](../README.md#路线选择)按你手上的输入分流；这里按执行模式对照，帮你确认立项时该选哪一档。`/fenix-new` 评估复杂度时看的是影响面、模块数，UI 与数据迁移，以及预期的验证场景数，据此给出模式建议并写入 SPEC 的 `mode` 字段，未写时按 `full` 处理；你也可以用 `--fast-track` 或 `--full` 显式指定。

| 模式 | 什么时候选它 | 框架会做什么 | 成本与耗时量级 |
|------|--------------|--------------|----------------|
| `full`（标准闭环） | 跨模块、有 UI 或数据迁移、验证场景较多，或你希望有独立验证兜底 | 实现、验证、裁决分段派发：implementer 写代码，verifier 执行场景，planner-judge 裁决；失败自动打回修复 | 多次 Agent 调用，耗时与成本更高 |
| `fast-track`（轻量通道） | 单点小改动、模块数不超过 1、无 UI 与数据迁移、预期验证场景不超过 3 个 | 把实现与验证合并为一次 Agent 调用，省去独立的 verifier 调用 | 一次 Agent 调用，更快更省 |

fast-track 运行失败不会回退为 full 模式：恢复重入仍走 fast-track 收尾路径。拿不准时按 `full` 走不会错；full 与 fast-track 的成本量级见[成本与预算](../guides/26-cost-and-budgets.md)。

## 人工决策点

框架把大部分环节自动化了，但下面这些事仍然交给你拍板。每一项都只在你遇到对应时刻才会用到。

![账本行菜单「Change status」打开的修改状态弹窗：推送审批与归档两个人工入口都在这里](../images/03-change-status-modal.png)

![待激活的 SPEC 在列表里带 Pending activation 标签，激活前不会被派发](../images/03-ledger-pending-activation.png)

| 决定 | 何时用到 | 操作 |
|------|----------|------|
| approve | SPEC 到达 `done`、验证已通过并等你放行时 | 运行 `/fenix-approve` 审阅改动并推送；`gates.approve_mode` 设为 `auto` 时则会自动推送 |
| 晋升 manual 档 | 希望草稿先停在 `drafted` 让人读一遍再放行时 | 把 `gates.promote_mode` 设为 `manual`，之后在 Dashboard 点「晋升 ready」或运行 `python3 bin/fenix_cli.py promote <spec>` |
| 冻结与解冻 | 想立刻停下某个 SPEC 名下所有在跑的 Agent、又希望之后还能原地续做时 | 在 Dashboard 冻结它；问题处理完再解冻，框架会恢复冻结前状态并清空错误 |
| 回炉 | SPEC 因 tasks.md 仍有未勾选任务而停在 `verified` 时 | 在 Dashboard「修改状态」弹窗里确认回炉，或运行 `python3 bin/fenix_cli.py reflow <spec>`，把它复位到 `ready` 重新派发实现 |
| 恢复运行 | SPEC 是你手动取消 run 后进入的取消保持态时 | 在 Dashboard 详情行点「恢复运行」；若有保留分支会接着做，否则按全新派发重排 |
| 告警处置 | Dashboard 横幅或「运维」页出现升级告警时 | 你判断是环境、配置还是方案问题，处理后在人工告警视图点「标记已处理」；解冻或 SPEC 到达终态时相关告警会自动闭环 |
| evo 建议接受 | 每日自省给出 `evo-*` 改进建议时 | 在设置页「建议改进项」表格里点「同意」或「拒绝」；同意会生成同源 SPEC 进入流水线，打开「允许框架自改进」开关后则自动接受 |

## 执行模式对比

![full 模式与 fast-track 模式对比泳道：full 模式泳道依次经过实现、验证与裁决三次 Agent 调用，适用于跨模块、含 UI 或数据迁移以及验证场景多的需求；fast-track 模式泳道把实现与验证合并为一次调用，适用于单点小改动、无 UI 与数据迁移以及验证场景不超过 3 个的需求；右侧警示标签写明失败不回退，即 fast-track 失败后仍走 fast-track 收尾，不会切到 full 模式。](../diagrams/full-vs-fast-track.svg)

full 模式把实现、验证与裁决拆成三次独立调用：implementer 在独立 worktree 中写代码，verifier 启动被测实例、执行场景并生成报告，planner-judge 依据报告判定通过或打回。fast-track 把实现与验证合并为一次调用，省去独立验证轮次与部分 worktree 开销，token 消耗更低；代价是没有独立 verifier 兜底，所以只适合影响面小、验证简单的需求。

立项后 full 与 fast-track 的分流由 daemon 按 SPEC 的 `mode` 字段执行。草稿晋升前是否还要经过方案评审，见[生命周期与状态机](03-lifecycle.md)的 `drafted` 与 `reviewing` 两节。

## Agent 分组概览

Fenix 共有 14 类 Agent，按职责分四组。你会在 Dashboard 的不同位置看到它们的工作痕迹：

| 组 | 角色 | 负责什么 |
|----|------|----------|
| 执行组 | implementer、fast-track、verifier | 在 worktree 中写代码、跑测试并交付实现或验证结果 |
| 评审组 | planner-plan、planner-judge、spec-review、code-review、dispute-judge | 在实现前评审方案、在验证后裁决通过或失败、在争议与代码审查中给出独立判断 |
| 守护组 | administrator、arbiter、repair、code-fix | 诊断困境、仲裁升级、修复 merge 冲突并批量修复代码审查发现的问题 |
| 进化组 | self-review、evolution | 定时自省、发现可改进项并生成 `evo-*` 建议 |

![Agent 拓扑图：四组共 14 类 Agent 围绕中央的 STATE 文件组织，执行组含 implementer、fast-track 与 verifier；评审组含 planner-plan、planner-judge，以及 spec-review、code-review 和 dispute-judge；守护组含 administrator、arbiter 以及 repair 与 code-fix；进化组含 self-review 与 evolution；PM Engine 高亮为调度中枢并向各组派发任务，各组以虚线边读写 STATE。](../diagrams/agent-topology.svg)

每类 Agent 读什么与产出什么、在 Dashboard 哪里能看到，以及卡住了怎么办，见[Agent 角色一览](25-meet-the-agents.md)。

## Worktree 隔离

每个 implementer、verifier 或 repair run 都在独立的 git worktree 中工作。隔离的用处在于：并行的多个 SPEC 各改各的工作区，互不交叉污染；run 结束后 worktree 自动清理，不留垃圾目录；代码完成后经 merge-back 合并回主分支。没有可保留的成果时从主干新建 worktree；中断或失败后若已有未合并提交，框架会尽量在原分支续做。相关配置键与默认行为见[配置参考 · worktree](../reference/09-config.md#worktree)。

## LLM Provider 隔离

同一 daemon 里，不同 Agent 角色可以绑定到不同的模型通道（Provider）：实现者与评审者可以走不同账号。绑定之后，框架派发该角色时会为它准备一份独立的配置根目录，让它在与你的日常会话完全隔离的环境里运行，账号、配额与故障域各不相同，互不影响。

隔离不能靠简单覆盖进程环境变量实现：claude CLI 的用户级设置优先级高于进程环境变量，仅注入网关地址会被你自己的配置静默覆盖，绑定就失效了。因此框架选择切换整个配置根目录，从根上绕开用户设置。代价是会话类数据随配置根目录一起隔离：技能与插件仍全局共享，但会话记录、任务数据各 Provider 一份，跨 Provider 不能续跑；部分工具族的可用性也由网络路径决定。未绑定 Provider 的角色保持原样，沿用你的默认通道。配置键、Provider 条目 schema 以及隔离目录布局与共享/隔离边界见[配置参考 · llm](../reference/09-config.md#llm)。

## 多项目机制

Dashboard 支持同时监控多个 Fenix Harness 项目。每个项目拥有自己的 `.fenix/config.yaml` 与独立运行的 daemon，互不干扰；Dashboard 把它们聚合到同一界面里，跨项目的状态、告警与进度一目了然。项目如何注册、启动与切换见 [Dashboard 操作手册](../guides/08-dashboard.md)，各项目配置的合并与生效方式见[配置参考](../reference/09-config.md)。

## 术语表

| 术语 | 一句话解释 |
|------|-----------|
| **SPEC** | SPEC 是一份把需求背景、设计、验收与任务清单写在一起的规格说明书；例如团队书签墙的「按标签筛选」需求会生成一个 `spec/changes/bookmark-tag-filter/` 目录。 |
| **STATE.md** | `.fenix/STATE.md` 是记录每个 SPEC 当前状态与元数据的文件；例如你打开它就能看到团队书签墙的 SPEC 正处在 `implementing`。 |
| **worktree** | worktree 是 git 为单个 SPEC 的实现 run 准备的独立工作区；例如两个 SPEC 同时实现时各自在独立目录里改代码，分支互不干扰。 |
| **verify.yaml** | `verify.yaml` 是项目级验证契约，声明如何构建、启动和访问被测实例；例如团队书签墙会在其中声明启动本地服务并打开书签列表页。 |
| **场景 kind** | 场景 kind 说明一个验证场景属于页面（`web`）、HTTP 接口（`api`）还是命令与落盘（`cli`）；例如提交书签走 `api` 场景，列表筛选页走 `web` 场景。 |
| **门禁** | 门禁是验证结束后由 planner-judge 判定通过或失败的环节；例如场景全绿且报告完整才会放行到 `verified`。 |
| **熔断** | 熔断是预算耗尽或连续失败达到阈值后停止自动重派并转人工的机制；例如同一 SPEC 的实现尝试次数用满后会停在 `blocked` 并发出告警。 |
| **Provider 隔离** | Provider 隔离是按角色绑定不同模型通道并在独立配置根目录里运行 Agent 的做法；例如实现者用一个账号、评审者用另一个账号，配额与故障域互不影响。 |
| **困境信号** | 困境信号是 Admin Monitor 检测到的异常状态；例如 SPEC 卡在 `blocked`、实现抖动或 merge 反复失败都会产生信号。 |
| **BASE_URL 铁律** | BASE_URL 铁律要求验证场景里的 URL 永远改写为本次被测实例地址；例如场景里不会写死固定端口，框架会把它指向刚启动的新实例。 |
| **取消保持** | 取消保持是人工取消一个运行中的 run 后 SPEC 停下的状态；例如你取消一次实现后 SPEC 仍然停在原状态，直到你在 Dashboard 点「恢复运行」。 |
| **回炉** | 回炉是把因任务未勾选而停在 `verified` 的 SPEC 复位到 `ready` 重新派发实现的动作；例如确认剩余任务确实没做完时，在 Dashboard 修改状态弹窗里执行回炉。 |

## 相关文档

- [快速上手](01-quick-start.md) — 端到端流程实操
- [生命周期与状态机](03-lifecycle.md) — 11 个状态的详细转移规则
- [第一个真实 SPEC](23-first-spec-tutorial.md) — 用团队书签墙走一遍完整流程
- [Agent 角色一览](25-meet-the-agents.md) — 每类 Agent 的四要素卡片
- [为什么这样设计](24-why-fenix-works-this-way.md) — 设计选择背后的理由
- [验证体系](../guides/05-verification.md) — 验证流水线与 verify.yaml 契约
- [调度与治理规则](../guides/07-governance-safeguards.md) — 预算与熔断规则、告警分级
- [成本与预算](../guides/26-cost-and-budgets.md) — 花费量级与预算设置
