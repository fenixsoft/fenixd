# 核心概念与架构

> 最后更新：2026-12-03 ｜ 适用版本：≥ v0.2.30

理解 Fenix 的闭环自动化原理、Agent 角色分工与执行模式。

## 闭环自动化

Fenix 是一个**闭环**开发框架：需求输入后，从设计、实现、验证到发布全程自动化，仅在最终推送时需要人工审批。支撑这个闭环的是四个核心设计：

1. **SPEC 驱动**：一切工作围绕 SPEC（软件需求规格说明书）展开，每个 SPEC 对应一个 `spec/changes/<name>/` 目录
2. **状态机管控**：SPEC 生命周期由有限状态机（11 个状态、明确转移规则）驱动，杜绝模糊中间态
3. **闭环验证**：实现后自动启动被测实例、执行场景、判定通过/失败，失败自动打回修复
4. **唯一人工门禁**：`/fenix-approve` 推送审批是全流程中唯一需要人工参与的环节

## 架构概览

```mermaid
graph TB
    subgraph DAEMON ["Fenix Daemon"]
        FW["File Watcher\n（文件监听器，2 秒轮询）"]
        SC["Periodic Scan\n（兜底全量扫描，默认 30 分钟）"]
        AM["Admin Monitor\n（告警监视器）"]
        PM["PM Engine\n（调度引擎）"]
        SM["State Machine\n（状态机）"]
        FW -.-> PM
        SC -.-> PM
        PM --> SM
    end

    subgraph POOL ["Agent Pool（十四类 Agent）"]
        IMP["Implementer\n（实现者）"]
        VER["Verifier\n（验证者）"]
        PP["Planner-Plan\n（规划器）"]
        PJ["Planner-Judge\n（门禁法官）"]
        FT["Fast-Track\n（轻量实现）"]
        ADM["Administrator\n（自愈运维）"]
        SR["Self-Review\n（自省）"]
        DJ["Dispute-Judge\n（争议法官）"]
        EV["Evolution\n（自进化）"]
        REV["Spec-Review\n（方案评审）"]
        CR["Code-Review\n（代码审查）"]
        REP["Repair\n（合回救回）"]
        ARB["Arbiter\n（仲裁者）"]
        IMP ~~~ PP
        PP ~~~ FT
        VER ~~~ PJ
        PJ ~~~ ADM
        ADM ~~~ SR
        SR ~~~ EV
        DJ ~~~ REV
        REV ~~~ CR
        CR ~~~ REP
        REP ~~~ ARB
    end

    subgraph DASH ["Dashboard"]
        API["REST API\n（/api/*）"]
        WEB["Web UI\n（概览/项目/配置/运维/指挥中心/帮助）"]
        API -.-> WEB
    end

    PM --> IMP
    PM --> VER
    AM --> ADM
    SM -.-> API
    SM ~~~ IMP
    SM ~~~ VER
    SR ~~~ API
```

从图上可以看出分工：PM Engine 是调度中枢，做派发决策并唤起 Agent Pool 中的各类 Agent；State Machine 维护 SPEC 的状态转移；Admin Monitor 监视困境信号，必要时唤起 Administrator 自愈；File Watcher 监听文件变化反馈给 PM Engine，Periodic Scan 则按固定间隔做兜底全量扫描，捞出监听器漏掉的事件与没有事件源的孤儿态。对外则由 REST API 把状态暴露给 Web UI 展示。

两条入边的分工是理解调度的关键：**正常唤醒靠文件监听（2 秒级），兜底扫描只是安全网**。各唤醒源的间隔、成本实测与已知盲区见[调度与治理规则](../guides/07-governance-safeguards.md#调度节拍spec-何时被唤醒)。

## 十四类 Agent 角色

| Agent 类型 | 职责 | 触发时机 |
|-----------|------|---------|
| **implementer**（实现者） | 在独立 worktree 中编写代码，实现 SPEC tasks | SPEC 状态 `ready` |
| **verifier**（验证者） | 启动被测实例、执行验证场景、生成验证报告 | SPEC 状态 `implemented` |
| **planner-plan**（规划器） | 生成验证场景与行动计划 | 验证流水线阶段 1 |
| **planner-judge**（门禁法官） | 判定验证是否通过，决定 verified/bug-found | 验证流水线阶段 3 |
| **fast-track**（轻量实现） | 合并 implementer + verifier 为单次调用，减少 token 消耗 | 满足 fast-track 条件时 |
| **administrator**（自愈运维） | 检测困境信号、诊断根因、尝试自动修复 | Admin Monitor 唤起 |
| **self-review**（自省） | 每日自动审查实现质量、配置一致性 | 定时触发 |
| **dispute-judge**（争议法官） | 对实现者/验证者的声明争议做只读裁决 | 争议仲裁触发 |
| **evolution**（自进化） | 从自省报告提炼需求、批量产出 evo-* SPEC | 定时触发 |
| **spec-review**（方案评审） | 阅读 SPEC 三文档做方案级评审（goal-fit/hole/regression），结论 approved/repaired/rejected | `drafted → reviewing` 晋升门禁 |
| **code-review**（代码审查） | 周期性仓库级代码审查，问题沉淀为可追踪台账（`.fenix/code-review/items.jsonl`），供项目页「代码审查」分面消费并生成 fix-cr-* 修复 SPEC | 每日自省时点同步触发 / 项目页「代码审查」分面手动触发 |
| **code-fix**（代码修复） | 按批修复 code-review 台账的 `open` 条目：在独立 worktree 内修复并提交，全量回归通过才合回主树 | 审查收尾产生新 `open` 条目 / full scan 周期兜底 / 项目页「代码审查」分面手动触发 |
| **repair**（合回救回） | merge-back 冲突定向救回：在实现 worktree（或换壳全新 worktree）内修复冲突合并并完成验证 | 实现代码合回主分支发生冲突时 |
| **arbiter**（仲裁者） | 处置链第二级全局视野裁决：冻结升级/Admin 配额耗尽时接单，按自主处置白名单动作并落报告与 outcome 双道硬门 | 处置链升级边触发（Admin 让位/配额耗尽/冻结鉴定） |

## full 模式 vs fast-track 模式

Fenix 有两种实现-验证路径，在立项时定档：/fenix-new 按需求复杂度评估给出建议，与用户确认后写入 SPEC 的 `mode` 字段（缺省 `full`），daemon 按该字段分流派发。

### full 模式（标准闭环）

```mermaid
sequenceDiagram
    participant PM as PM Engine
    participant IMP as Implementer
    participant VER as Verifier
    participant JUDGE as Planner-Judge

    PM->>IMP: 派出 implementer
    IMP->>IMP: 在 worktree 中编写代码
    IMP->>PM: 完成 → implemented
    PM->>VER: 派出 verifier
    VER->>VER: 构建→启动→场景→报告
    VER->>PM: 完成验证报告
    PM->>JUDGE: 派出 planner-judge
    JUDGE->>JUDGE: 判定 verified/bug-found
    JUDGE->>PM: 判定结果
```

### fast-track 模式（轻量合并）

fast-track 把实现与验证合并为单次 Agent 调用，省去独立的 verifier 调用与部分 worktree 开销，token 消耗更低。适用条件是影响面小且验证简单，立项评估的四维参考：单点小改动、模块数不超过 1、无 UI 与数据迁移、预期验证场景不超过 3 个；/fenix-new 据此给出建议，用户也可用 `--fast-track`/`--full` 显式指定。运行失败也不会回退为 full 模式——恢复重入仍走 fast-track 收尾路径。

## Worktree 隔离

每个 implementer/verifier run 都在独立的 git worktree 中工作。隔离带来三层保障：并行的多个 SPEC 实现互不交叉污染；run 结束后 worktree 自动移除，不留垃圾目录；代码完成后经 merge-back 合并回主分支。

## LLM Provider 隔离

同一个 daemon 里，不同 Agent 角色可以绑定到不同的模型通道（Provider）：实现者走一个账号，评审者走另一个账号。绑定之后，框架派发该角色时会为它准备一份**独立的配置根目录**，让它在与你日常会话完全隔离的环境里运行——不同账号、不同配额、不同故障域，互不影响。

隔离不能靠简单的环境变量覆盖实现：claude CLI 的用户级设置优先级高于进程环境变量，仅注入网关地址会被用户自己的配置静默覆盖，绑定沦为死代码。因此框架选择切换整个配置根目录，从根上绕开用户设置。代价是会话类数据随配置根目录一起被隔离——技能与插件仍全局共享，但会话记录、任务数据各 Provider 一份，**跨 Provider 不能续跑**；部分工具族的可用性也由网络路径决定。未绑定 Provider 的角色保持原样，沿用你的默认通道。

完整的配置键、Provider 条目 schema、隔离目录布局、共享/隔离边界与观测方式，见[配置参考 · llm](../reference/09-config.md#llm)。

## 多项目机制

Dashboard 支持同时监控多个 Fenixd 项目。每个项目拥有自己的 `.fenix/config.yaml` 与独立运行的 daemon，互不干扰；Dashboard 把它们聚合到同一个界面里，跨项目的状态、告警与进度一目了然。

## 术语表

| 术语 | 含义 |
|------|------|
| **SPEC** | 软件需求规格说明书，对应 `spec/changes/<name>/` 目录 |
| **STATE.md** | `.fenix/` 目录下的状态文件，记录所有 SPEC 的当前状态与元数据 |
| **worktree** | Git 工作树，提供隔离的代码工作区 |
| **verify.yaml** | 项目级验证契约，声明构建、启动、就绪探针（纯 CLI 交付可只声明 prepare） |
| **场景 kind** | 验证场景形态（web/cli/api）：页面→web、HTTP 端点→api、命令/落盘→cli；混合交付拆场景 + `depends_on` 串接 |
| **门禁** | 验证后由 planner-judge 判定通过/失败的环节 |
| **熔断** | 预算耗尽或连续失败达到阈值后停止自动重派，升级人工 |
| **Provider 隔离** | 按 Provider 名切分配置根，让 Agent 的模型通道绝对生效（详见 [LLM Provider 隔离](#llm-provider-隔离)） |
| **困境信号** | Admin Monitor 检测到的 SPEC 异常状态（卡住、抖动、合并反复失败等） |
| **BASE_URL 铁律** | 验证场景的 URL 永远改写为本次被测实例地址，确保测到最新代码 |

## 相关文档

- [快速上手](01-quick-start.md) — 端到端流程实操
- [生命周期与状态机](03-lifecycle.md) — 11 状态详细转移规则
- [验证体系](../guides/05-verification.md) — 三步流水线与 verify.yaml 契约
- [调度与治理规则](../guides/07-governance-safeguards.md) — 预算、熔断、告警分级
- [最佳实践](../guides/20-best-practices.md) — SPEC 粒度、验收写法与常见反模式
