# 配置参考

> 最后更新：2026-12-21 ｜ 适用版本：≥ v0.2.31

本章说明哪些配置键可调、每个键的默认值/范围/生效方式是什么、两级配置如何合并热更新，以及模板值与代码缺省有哪些差异。Fenix 配置分两级合并，大部分键支持 30 秒热更新，少数需重启 daemon 生效；本章按「常用键速查 → 全键参考 → 合并规则」组织，末尾附模板漂移点与 Dashboard 设置页映射。

## 常用键速查

最常调整的几组键及其默认值。语义、取值范围与生效方式见下方全键表对应小节。

| 想调整什么 | 配置键 | 默认值 |
|------------|--------|--------|
| 同时运行的 Agent 上限 | `agents.max_concurrent` | 5 |
| 每个 SPEC 的实现尝试预算 | `agents.impl_run_budget` | 6（模板 4） |
| 单 SPEC Token 预算（百万） | `agents.token_budget_millions` | 50 |
| 每日 Agent 运行总数上限 | `agents.daily_run_limit` | 50（模板 300） |
| 推送前人工审批 / 草稿人工晋升 | `gates.approve_mode` / `gates.promote_mode` | manual / auto |
| 角色模型通道分配 | `llm.providers` / `agents.models` | 空（走默认网关） |
| 验证契约（构建/启动/就绪） | `.fenix/verify.yaml`（独立文件，非 config.yaml） | — |
| 自动更新通道 | `update.*` | 见 [update](#update自动更新) 节 |
| 调度兜底扫描间隔 | `schedule.poll_interval_minutes` | 30 分钟 |

> 完整键清单与边界值以本章下方「config.yaml 全键分组表」为准；模板注释与代码缺省不一致的点集中列在[模板值与代码缺省不一致](#模板值与代码缺省不一致)。

## config.yaml 全键分组表

### project

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| name | — | 字符串 | 重启 |
| type | — | web/cli/library/api | 重启 |
| root | `.` | 项目根相对 .fenix/ | 重启 |
| description | 空 | 文本（中文简介） | 热更新 |
| description_en | 空 | 文本（英文简介；为空时英文界面回退显示 description） | 热更新 |

### general

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| locale | `zh` | `zh` / `en`（白名单外值加载期报错） | 热更新（每次派发构建提示词时读取） |

`general.locale` 决定 **agent 产物语言**：每条 agent 提示词末尾由框架注入「产物语言」段，声明产物（文档、描述、标题、理由、报告、台账字段）**无 SPEC `locale` 时**一律用项目 locale 对应的语言书写；代码标识符、路径、命令、枚举值、JSON 键与日志原文保持原样，引用用户或 SPEC 原文时不翻译。CLI 人读输出与后端展示消息同样跟随该键（`--lang` 参数 > `FENIX_LANG` 环境变量 > `general.locale` > 缺省 `zh`）。

**SPEC 级覆盖**：`.spec.yaml` 的可选字段 `locale`（取值 `zh` / `en`）优先于项目键，产物语言解析优先级为 SPEC `locale` → 项目 `general.locale` → `zh`。有 SPEC 对象的构建路径（实现、评审、验证、修复车道）按 SPEC 解析；无 SPEC 对象的路径（每日自省、evolution 条目复核、周期代码审查）与知识页车道保持项目 locale。该字段由 /fenix-new 立项写入（缺省等于项目 locale，用户以其他语言起草时写对应值，`--modify --locale` 可改），evolution 落盘写当时的项目 locale；晋升 lint 对白名单外取值打回，缺失不违规。存量 SPEC 无该字段，行为与此前完全一致。

**产物语言与 Dashboard 界面语言解耦**：界面语言（跟随宿主或浏览器偏好，存浏览器 localStorage `fenix.locale`，无配置键）属于看 Dashboard 的人；产物语言属于项目。英文界面查看 `general.locale: zh` 的项目时，界面文案为英文，agent 产物仍为中文（除非该 SPEC 自带 `locale: en`）。

**SPEC 双语标题写入规则**（`.spec.yaml`，由 /fenix-new 立项时生成）：

- `title`：项目 locale 语言的展示标题，**必填**（晋升 lint 硬门，缺失打回 drafted）；
- `title_en`：英文展示标题，可选；缺失时晋升只记一条告警、不拦截（存量 SPEC 的英文标题由框架批量回填）；
- `locale`：该 SPEC 的工作语言（= agent 产物语言），**可选**，取值 `zh` / `en`，缺省等于项目 locale；写入点为 fenix-new 立项与 evolution 落盘，`--modify --locale <zh|en>` 可改（未指定保留原值）。出现时取值必须在 `zh` / `en` 白名单内（晋升 lint 硬门，白名单外打回 drafted），缺失不违规。

长度纪律（中文 5-25 字、英文 5-80 字符）只约束生成侧；读侧与 API 容错透传。Dashboard 按界面语言选择展示标题并回退另一语言（见 [Dashboard 操作手册](../guides/08-dashboard.md#spec-标题按界面语言选择)）。

### schedule

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| poll_interval_minutes | 30 | 分钟 | 热更新 |
| daily_report_time | `"09:00"` | HH:MM | **死键**：全仓无读点，每日报告当前未挂调度（键保留占位，配置不生效） |

`poll_interval_minutes` 是**兜底**全量扫描的间隔（正常唤醒靠 2 秒的文件监听器），它的取值理由与「盲区」见[调度节拍](../guides/07-governance-safeguards.md#调度节拍spec-何时被唤醒)。调小它主要影响恢复动作的副作用放大半径，而非扫描成本（实测中位 26.7 ms）。

### agents

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| max_concurrent | 5 | ≥1 | 热更新 |
| max_retries | 3 | ≥0 | 热更新 |
| impl_run_budget | **代码缺省 6**（模板 4） | 1-10 | 热更新 |
| token_budget_millions | **代码缺省 50**（模板 50） | 0-1000（0=关闭） | 热更新 |
| max_turns | **代码缺省 300**（模板 400） | ≥1 | 热更新（下一次 run 生效） |
| daily_run_limit | **代码缺省 50**（模板 300） | ≥0（0=无限） | 热更新 |
| run_timeout_seconds | 9000 | ≥1 | 热更新 |
| timeout_overrides.<角色> | —（无覆盖） | 秒数（见下节） | 热更新 |
| impl_run_budget_max | 100 | 正整数（硬天花板 1000） | 热更新 |
| verify_redo_budget | 3 | ≥0 | 热更新 |
| run_stall_budget_enabled | false | bool | 热更新 |
| run_stall_budget_stalls | 5 | 正整数 | 热更新 |
| run_stall_budget_window_minutes | 10 | 正整数（分钟） | 热更新 |
| subagent_model_override | "" (空串=使用 provider model) | 模型名字符串 | 热更新（下一次派发生效） |
| use_new_verifier | true | bool | 热更新（下一轮验证生效） |

补充语义：

- `impl_run_budget_max`：实现尝试预算的**上限键**；per-spec 覆盖（STATE 字段 `impl_run_budget_override`）与全局 `agents.impl_run_budget` 都按它夹紧；上限键自身再受硬天花板 1000 约束（防极端配置使预算闸门事实上失效）。
- `verify_redo_budget`：daemon 重启后 testing 态恢复路径的重验预算（缺省 3），只对「重启 → 自动重验」这一条路径计数（`bump_verify_redo_count`），超限以 `verify_redo_exhausted` 冻结转人工；正常运行轮的重验不占它。
- `run_stall_budget_*` 三键：run 止损开关与参数（缺省关闭），语义与排查见[调度与治理规则](../guides/07-governance-safeguards.md#run-止损run-stall-budget)。

### agent（harness 进程边界选型）

顶层 `agent` 段（单数，区别于复数的 `agents` 段）声明子代理跑在哪种 harness 进程边界上：

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| agent.harness | `claude` | claude/dsh | 热更新（影响下一次派发） |
| agent.dsh_web_url | `http://127.0.0.1:3080` | URL | 热更新 |
| agent.dsh_session_tidy | `true` | bool | 热更新 |
| agent.dsh_api | — | dsh 通道协议段 | 热更新 |

`claude`（缺省）= 每个子代理一个 Claude Code CLI 子进程；`dsh` = DSH headless 通道。`agent.harness` 非法值回退 `claude` 并 WARNING；选择 `dsh` 时派发前置健康检查校验 Bundle 安装/版本/挂载，不通过该次派发 fail-fast 终态（`agent.dsh_web_url` 指向在线实例）。设置页「系统」页签可切换。

### agents.（瞬断治理）：provider 网关瞬时故障的退避与熔断

`agents.subagent_model_override`：子代理（`Explore`/`general-purpose`/`Plan`）在直连 Provider 车道下的模型覆盖。非空时，隔离 `settings.json` 的 env 子代理 tier 映射（`CLAUDE_CODE_SUBAGENT_MODEL` / `ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL`）使用该值而非 provider 自身 `model`。空串（缺省）= 使用 provider model。`agents.subagent_model` 为无读点的死键，不生效，不建议配置。

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| transient_backoff_schedule | `30,60,120` | 逗号分隔正整数秒序列；空串关闭原地退避 | 热更新 |
| transient_redispatch_delay_seconds | 600 | ≥0 | 热更新 |
| transient_break_threshold | 3 | ≥0（0=关闭熔断） | 热更新 |
| transient_break_window_seconds | 600 | ≥0 | 热更新 |
| transient_break_cooldown_seconds | 600 | ≥0 | 热更新 |
| transient_unseal_backoff_base_seconds | 60 | 非负整数秒（0=禁用解封渐进恢复） | 热更新 |
| transient_unseal_backoff_max_seconds | 600 | 正整数秒 | 热更新 |
| transient_unseal_probe_window_seconds | 120 | 非负整数秒 | 热更新 |
| transient_unseal_stable_window_seconds | 1800 | 正整数秒 | 热更新 |
| transient_unseal_release_stagger_seconds | 30 | 非负整数秒（0=禁用错峰放行） | 热更新 |

`agents.transient_*` 五键治理 provider 网关瞬时故障（model 拒绝 / 5xx / 断连）；
非法值自动回退缺省。设置页「系统」页签「瞬断治理」分组可编辑五键。

- `transient_backoff_schedule`：瞬断首败后同 provider 原地退避的秒序列，长度=单
  attempt 内原地重试上限。缺省 `30,60,120` 表示首败等 30s、再败等 60s、第三次等 120s
  后仍失败才走换链逻辑；留空 `""` 关闭原地退避（回退到既有换链 + switch 冷却行为）。
  原地重试不递增 attempt 计数、不触发 switch 冷却、不改链指针。
- `transient_redispatch_delay_seconds`：dispatch 层遇到 `[provider-transient]` 终态
  失败后延迟重派的等待秒数（仿秒挂冷却定时器模式），等待期内不写 retries exhausted、
  不消耗死亡豁免预算。缺省 600。
- `transient_break_threshold` / `transient_break_window_seconds` / 
  `transient_break_cooldown_seconds`：全局同错误指纹熔断。窗口（window）内同一错误
  指纹（错误文本归一化：剥离 model 名/时间戳）出现次数达阈值（threshold）→ 冻结全部
  新 run 派发冷却（cooldown）秒并发 major 告警（15 分钟节流）；冷却到期自动恢复且
  窗口计数清零。阈值 0 关闭熔断。熔断状态进程内存、daemon 重启清零。

`agents.transient_unseal_*` 五键治理熔断**解封之后**的渐进恢复（态序：冻结 > post-unseal hold > 探针观察窗 > 错峰放行 > open，机制与排查入口详见[调度与治理规则](../guides/07-governance-safeguards.md#瞬断熔断与解封渐进恢复)）。注意这五键未纳入设置页「系统」页签的「瞬断治理」分组（该分组只含本节前五键），属 YAML-only。

### agents.timeout_supervision

| 键 | 默认值 | 生效方式 |
|----|--------|---------|
| enabled | true | 热更新 |
| extension_seconds | 1800 | 热更新 |
| max_extensions | 2 | 热更新 |
| absolute_max_seconds | 7200 | 热更新 |
| judge_window | 600 | 热更新 |

### agents.timeout_overrides（按角色的 run 超时覆盖）

按 agent 角色覆盖全局 `agents.run_timeout_seconds`。键 = 角色名，白名单（`core/config.py` 的 `TIMEOUT_OVERRIDE_KEYS`）为 KNOWN_AGENT_TYPES 全集（implementer / fast-track / planner-plan / planner-judge / verifier / administrator / self-review / spec-review / dispute-judge / code-review / code-fix 等，向 `agents.models` 新增角色即同步放开同名键）+ `repair` + `supervision-judge`。

| 规则 | 说明 |
|------|------|
| 下限 | 覆盖值 ≥ 300 秒（`TIMEOUT_OVERRIDE_MIN_SECONDS`）；非法/越界整条忽略 + ERROR 告警，回落全局值 |
| supervision-judge 特例 | 允许 ≥1 秒：它是内部轻量判定子进程（liveness judge 的 `judge_timeout_seconds`，缺省 120），不是长 run，不参与 absolute_max 派生 |
| 优先级 | 角色覆盖值优先于全局 `run_timeout_seconds`（缺省 9000） |
| absolute_max 派生 | 覆盖值参与该角色 `absolute_max_seconds` 的派生（生效超时 + 续期预算 × extension_seconds），超时监督按覆盖后的口径判定 |

```yaml
agents:
  timeout_overrides:
    implementer: 14400       # 长链条实现 run 放宽到 4 小时
    supervision-judge: 90    # liveness judge 子进程，秒级即可
```

### llm

Agent 可用的模型通道（Provider）注册表。未配置 = 空注册表，所有角色走默认网关（用户 `~/.claude/settings.json` 决定的通道）。

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| llm.providers | `[]` | 列表，条目 schema 见下 | 热更新 |

每个 Provider 条目：

| 字段 | 必填 | 说明 |
|------|------|------|
| name | 是 | 唯一标识，被 `agents.models` 引用；同时用作隔离目录名（`.fenix/agent-config/<name>/`） |
| baseurl | 是 | Anthropic 兼容网关地址（注入 `ANTHROPIC_BASE_URL`） |
| apikey | 是 | API Key，只注入子进程环境变量，不写入任何磁盘文件（`.fenix/config.yaml` 已 gitignore） |
| model | 否 | 该 Provider 的默认模型名，分配元素未带 model 时的兜底 |
| env | 否 | 附加环境变量 dict（如 `CLAUDE_CODE_MAX_CONTEXT_TOKENS`），随 Provider 注入 |
| billing | 否 | 计价配置：`enabled`（bool）+ `prices`（按 model 行级单价 `input/output/cache_read/cache_creation_per_million`），供成本展示 |

### agents.models

按 Agent 角色声明模型通道，键取 13 个角色：`implementer` / `fast-track` / `planner-plan` / `planner-judge` / `verifier` / `administrator` / `self-review` / `spec-review` / `dispute-judge` / `code-review` / `code-fix` / `knowledge-distiller`（归档蒸馏车道，随 SPEC 归档单点派发）/ `arbiter`（仲裁分配）。未知角色键降级跳过并 ERROR 告警（新角色键需重启 daemon 使白名单生效）；未分配的角色走默认网关。

> **code-review（周期性代码审查）**：`agents.models.code-review` 可为其独立分配模型；未配置时模型链依次回退 `agents.models.self-review` → `agents.models.administrator` → `admin.agent_model` → 默认网关（与 evolution 同型链）。

```yaml
agents:
  models:
    implementer:                    # 单 Provider：最简形态
      provider: "volc-engine"
      model: "deepseek-v4-flash"    # 角色级默认模型
    planner-plan:
      provider:                     # 候选链：按序 failover
        - "aliyun"                  #   字符串元素
        - provider: "bigmodel.cn"   #   对象元素，可带元素级 model
          model: "glm-5"
      model: "deepseek-v4-pro"      # 链元素未带 model 时的角色级兜底
```

**候选链与 failover**：`provider` 支持字符串 / 字符串数组 / 对象数组（`{provider, model?}`）及混合。attempt 级派发角色（implementer / verifier / planner / fast-track）按链序选择首个未熔断、未处于切换冷却的候选；切换类错误（模型拒绝 / 5xx / 瞬断原地退避耗尽，见[瞬断治理](#agents瞬断治理provider-网关瞬时故障的退避与熔断)）失败后该 Provider 进入短冷却，同 run 下一次 attempt 自动前进到下一候选。administrator / self-review / dispute-judge / spec-review 只取链首选，不接 attempt 级 failover。

**模型名解析顺序**：链元素自带 model > 角色级 model > Provider 条目的 `model`；三者皆空的候选运行期跳过。模型名经 `--model` 直接发给网关，须填该网关支持的名字。`unrecognized_model` 报错先核对网关支持列表，多为网关瞬时故障，勿盲目改配置。

**生效链路**：配置了分配的角色，其 baseurl/apikey/model 经进程环境注入 + `CLAUDE_CONFIG_DIR` 隔离目录保证绝对生效。机制背景见[核心概念 · LLM Provider 隔离](../getting-started/02-concepts.md#llm-provider-隔离)；隔离目录布局与共享/隔离边界如下。

**隔离目录与共享边界**：Provider 的隔离目录固定为项目根 `.fenix/agent-config/<name>/`（`<name>` 即 Provider 条目名），按 Provider 名区分、按需幂等生成，全部 worktree 的 run 共用同一份。目录内 `settings.json` 按内容幂等重建：已存在且与将写入内容一致（含 `_schema_version` 标记）则跳过，修改宿主 `~/.claude/settings.json` 的 `enabledPlugins` 或 `.fenix/agent-settings.json` 后下次派发即按内容比对自动原子重写。共享与隔离的边界：

| 内容 | 处理方式 |
|------|---------|
| skills / plugins | **共享**：symlink 指向 `~/.claude/`，所有 Provider 同一份技能与插件 |
| settings.json | 按 Provider 重新生成：`enabledPlugins` 复制自 `~/.claude/settings.json`，hooks 复制自 `.fenix/agent-settings.json`；**宿主 `env` 不复制**（网关的模型映射类变量对直连 Provider 无用且有毒），分配了模型时按 Provider 写入子代理模型映射 `env`（`CLAUDE_CODE_SUBAGENT_MODEL` 与 `ANTHROPIC_DEFAULT_*_MODEL`） |
| 会话 transcript、任务数据、session-env、shell-snapshots、`.claude.json` | **按 Provider 隔离**（API Key 只经进程环境注入，不落盘） |

**为什么必须换整个配置根目录**：根因是 claude CLI 的优先级规则：`~/.claude/settings.json` 中 `env` 块的优先级高于进程环境变量。用户级 settings.json 若配置过网关地址（如 cc-switch 的 `ANTHROPIC_BASE_URL`），仅靠环境变量注入的 Provider 会被它静默覆盖，分配沦为死代码；实测 `--settings <file>` 也无法覆盖该 env 块，唯一有效手段是 `CLAUDE_CONFIG_DIR` 切换配置根目录。

**隔离带来的语义**：跨 Provider 不能续跑：会话 transcript 存在于创建时的配置目录，切换 Provider 后携带旧 session id 去 `--resume` 必然「No conversation found」秒挂，规则是仅当 worktree 可复用且 Provider 未变时才续跑；`TaskCreate` 等工具族的可用性由网络路径决定（部分代理网关不提供、Provider 直连有，会话 init 时即定型）。未配置 Provider 分配的角色零隔离：不设 `CLAUDE_CONFIG_DIR`，透传 `~/.claude/settings.json` 走默认网关（官方模型名，由网关自行映射）。

**观测**：每个带 Provider 分配的 run 在 run 产物写 provider_marker，SPEC 详情时间轴可见该次 run 实际驱动的 `model@provider`。

### worktree

| 键 | 默认值 | 生效方式 |
|----|--------|---------|
| base_dir | `.claude/worktrees` | 重启 |
| implement_branch_prefix | `fenix` | 重启 |
| verify_branch_prefix | `fenix/verify` | **死键**：全仓无读点：verify 分支创建端硬编码 `fenix/verify-<spec>-<时间戳>` 前缀，本键配置不生效（键保留占位） |

### gates

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| require_push_approval | true | bool | **死键**：全仓无读点：push 是否人工审批由 `approve_mode` 单独决定（`auto` 即自动批准），本键配置不生效（键保留占位） |
| approve_mode | `manual` | manual/auto | 热更新 |
| promote_mode | `auto` | auto/manual | 热更新 |
| spec_review_mode | `auto` | auto/never | 热更新 |
| start_after_scope | `dispatch` | full/dispatch | 热更新 |

`gates.spec_review_mode`（方案评审门禁）：
- `auto`（默认）：草稿晋升时全部 SPEC 进入方案评审；仅当 `mode == fast-track` 且能力目录数 ≤ 1 且交付物声明条目 ≤ 3 且非 `evo-` 前缀时跳过评审直通 `ready`。`evo-` 前缀为硬否决项（永不跳过）。
- `never`：跳过方案评审门禁，drafted 晋升直接进入 ready 并调度（整体逃生门，行为回到无评审时代）。

设置页「审批」页签可调（与草稿晋升模式相邻）。评审流程与人工恢复路径见[治理规则](../guides/07-governance-safeguards.md#spec-方案评审门禁)。

`gates.start_after_scope`（定时拾取覆盖范围）：
- `dispatch`（默认）：`start_after` 只约束实现派发链：定时/待激活 SPEC 立即晋升并跑方案评审，实现等到点。
- `full`：`start_after` 同时约束晋升/评审入口：SPEC 停留草稿态，到期/激活才晋升并评审。

该键同时作用于定时值与 `manual` 哨兵；未配置时等价 `dispatch`（默认），需要守持行为的项目须显式设 `full`。

### verify

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| static_scope | `main` | main/worktree | 热更新（下一轮验证生效） |
| deps_mode | `hardlink` | prefer-offline/hardlink | 热更新（下一个 worktree 创建生效） |
| impl_code_review | `false` | bool | 热更新（下一轮实现收尾阶段生效） |
| impl_code_review_timeout_sec | `600` | 正整数 | 热更新（写入 run 级 ocr 配置，确定性生效） |
| impl_code_review_concurrency | `4` | 正整数 | 热更新（经车道命令注入硬生效） |
| impl_code_review_effort | `low` | low/medium/high | 热更新（经车道命令注入硬生效） |
| repo_code_review_concurrency | `2` | 正整数 | 热更新 |
| impl_code_review_mode | `gate` | gate/advisory | 热更新 |
| impl_code_review_lane_timeout_sec | `2400` | 正整数秒 | 热更新 |
| planner_max_concurrent | `0`（不节流） | 非负整数（正数 = verify 管线 planner 出题阶段并发上限） | 热更新（下一轮 planner run 生效） |

`verify.*` 与 `.fenix/verify.yaml` 的分工需要特别说明。`verify.*` 是 config.yaml 的命名空间，存放机器本地的运行时开关，不入库，随 config.yaml 热更新；而 `.fenix/verify.yaml` 是项目验证契约（prepare/serve/ready），随仓库提交、手工编辑，Dashboard 不会改写这个文件。deps_mode 也可以在 verify.yaml 顶层按项目声明 `deps_mode:`，优先于 config。

`impl_code_review_timeout_sec` / `_concurrency` / `_effort` 的补充语义：

| 键 | 语义 |
|----|------|
| `impl_code_review_timeout_sec` | ocr LLM 单请求超时（秒，含等待响应头），写入 run 级 `ocrcfg/.opencodereview/config.json` 的 `custom_providers.fenix-impl.timeout_sec`，**确定性生效**。不配置时 ocr 走其内置 300s 默认；实测 8 路并发 + 300s 单请求超时会撞穿首字节等待导致大面积文件级 timeout（`duration_to_headers_ms` 恰 300000）。缺省 600 秒 |
| `impl_code_review_concurrency` | ocr 并发子任务上限（`--concurrency`），由框架在审查车道启动时**直接注入命令行**、确定性生效。实测 8 路并发同时打同一 provider 网关会把首字节延迟放大到撞穿超时线，2 路对大 diff 又明显喂不饱，缺省取 4 |
| `impl_code_review_effort` | ocr 审查力度预设（`--effort`），同样经车道命令注入确定性生效。`low` 更快更省但 recall 偏低（ocr precision 优先的刻意取舍）；`medium` 为 ocr 官方默认；`high` 深度审查。缺省 `low`，与 ocr 内置 `medium` 不同 |

上述缺省取值（600/4/low）均比 ocr 官方默认值（300s/8/medium）更保守，宁慢勿废。超时更长避免大面积 timeout；并发更低避免网关排队；力度更轻以速度换覆盖，用户可随时上调。

另有三键：

| 键 | 缺省 | 语义 |
|----|------|------|
| `repo_code_review_concurrency` | 2 | 账户级 429 风暴防线，一键两用的 `ocr scan --concurrency` 缺省并行度同步为 2。全仓审查（手动全库 / 手动当期 / 周期档）的并行审查度，一个键同时注入提示词侧子代理并发与请求侧节流 |
| `impl_code_review_mode` | `gate` | 实现收尾审查的 join 裁决双档：`gate` 为 join 时存在非 rejected findings 即走 bug-found 打回修复轮；`advisory` 把 findings 一律入 code-review 台账、不打回 |
| `impl_code_review_lane_timeout_sec` | 2400 | 实现收尾触发的并行审查车道整体超时（秒） |

`verify.planner_max_concurrent` 控制跨 verify 管线的 planner 出题并发，设置页「并行」页签可调。`0`（缺省）不节流；配置正整数后按该上限收敛（与 `agents.max_concurrent` 正交，后者管的是全部 run 的进程并发）。

其中 `repo_code_review_concurrency` 与 `impl_code_review_mode` 已纳入设置页「质量」页签、`planner_max_concurrent` 在「并行」页签（节流开关 + 上限，0=不节流）；仅 `impl_code_review_lane_timeout_sec` 仍为 YAML-only。

### verify_engine（视觉校验）

web 场景视觉对比（`VisualDiffer.compare`）的稳健性配置。**Dashboard 设置页暂不纳入（YAML-only）**，两键经 config.yaml 的 `verify_engine` 段声明，后续按需补设置页 UI；未配置时取代码缺省，零迁移。

| 键 | 默认值 | 语义 |
|----|--------|------|
| verify_engine.visual_settle_timeout_ms | 3000 | 视觉截图前动画静置（settle）等待上限（毫秒）；0=禁用（行为与现状一致，逃生门）。截图前等待 `document.getAnimations()` 全部 finished，覆盖 CLS 检测不到的 opacity/transform 渐变动画（如 antd Modal ~300ms fade）；达上限仍有未完成动画（如 SSE 驱动的循环动画）按超时退化继续截图，不放大失败 |
| verify_engine.visual_retake_max | 2 | SSIM 低分（pass=False，含 warning 档）自动重拍次数上限；每次重拍前重新 settle，取最高 SSIM 分作最终结果；重拍耗尽仍低则维持原判定（不放宽阈值、不掩盖真回归）。首拍即通过零重拍零附加开销 |

```yaml
# 示例：放宽 settle 上限、关闭重拍
verify_engine:
  visual_settle_timeout_ms: 5000
  visual_retake_max: 0
```

契约的 serve/ready 形态按场景集 kind 自动反推（多形态验证，见[验证体系](../guides/05-verification.md)）：**纯 cli 场景集**跳过 serve/ready（不回退 `commands.start`，prepare 失败仍是唯一环境门）；**含 web/api 场景**则 serve 段（或 `commands.start` 兜底）必须有效，缺失时验收报错打回 plan；**混合场景集**照常起实例，cli 场景额外获得 `FENIX_VERIFY_BASE_URL` / `FENIX_VERIFY_PORT` 注入（框架值优先）。纯 CLI 交付的项目只需 `prepare`（构建/命令可用性），无需 serve 段。

deps_mode 仅对 nodejs 项目生效，供给入口是 package.json/node_modules，其他项目自动跳过、零副作用。C/C++/Java 等其他语言的依赖安装与构建经 verify.yaml 的 prepare 声明（语言无关，如 `mvn package`、`cmake --build`），依赖缓存多为用户级天然共享。

### pm.push

| 键 | 默认值 | 生效方式 |
|----|--------|---------|
| retry_backoff_seconds | `[300, 900]` | 热更新 |
| max_retries | 3 | 热更新 |

### knowledge（项目知识真相源）

项目知识真相源 `spec/knowledge/` 的开关与蒸馏车道配置（目录结构与车道机制见[知识真相源](14-knowledge-atlas.md)）：

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| knowledge.enabled | `true` | bool（蒸馏总开关） | 热更新 |
| knowledge.audit_enabled | `true` | bool（体检车道开关，默认随每日检查点开启） | 热更新 |
| knowledge.audit_run_at | `"04:00"` | HH:MM（本地时间） | 热更新 |
| knowledge.no_conflict_exempt | `true` | bool（疑点台账内容豁免） | 热更新 |
| knowledge.escalate_after_rounds | `2` | 正整数 | 热更新 |
| knowledge.escalated_stale_days | `7` | 正整数（天） | 热更新 |
| knowledge.model | —（无） | 裸模型名 | 热更新 |

- `enabled` / `audit_enabled`：设置页「归档」页签「真相源」卡片可编辑（页签键 misc 对应「归档 + 真相源」语义），写入项目 config.yaml 的 `knowledge` 段。
- `audit_run_at`：每日体检的触发时点（本地时间 HH:MM）。体检在「当日未跑过」之外还须到达该时点才执行：未到点静默跳过且不计当日已跑，到点后的第一个检查点执行，同一天仍只跑一次。默认 `04:00`，与自省（缺省 02:00）、代码审查（缺省＝自省时点 + 30 分钟）的起跑时点错开，避免审计与它们同挤同一批网关窗口；配置为非法值（非字符串或格式不符）时回退默认 `04:00` 并留一条配置告警。疑点仲裁清单的消费不受该时点影响，每个检查点照常进行。
- `no_conflict_exempt`：语义项转写判定「无矛盾」计误报的内容豁免开关。
- `escalate_after_rounds`：同一疑点连续 N 轮复核均无确定性判定即升级待人工（豁免解冻重派不计入轮次）；`escalated_stale_days`：escalated 条目挂起超过该天数时对涉事知识页写 disputed 超龄注记。
- `model`：归档蒸馏 spawn 的显式裸模型名；未配置（缺省）时 spawn 不传 `--model`，生效模型名由宿主 `ANTHROPIC_DEFAULT_*_MODEL` 别名解析（此时打一次 WARNING）。已下线的 `graph_enabled` 键被静默忽略。除 enabled/audit_enabled 两键外均为 YAML-only。

### admin

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| enabled | true | bool | 热更新 |
| interval_minutes | 5 | 正数（分钟） | 热更新 |
| escalation_cooldown_minutes | 60 | 非负数（分钟） | 热更新 |
| merge_breaker_threshold | 2（复用 `agents.merge_breaker_threshold`） | 正整数 | 热更新 |
| agent_model | 复用默认模型 | 模型名 | 热更新 |
| shutdown_drain_seconds | **模板 0**（代码缺省 1800） | 非负整数（0=快速停机） | 重启 |
| review_stall_minutes | 30 | 正数（分钟） | 热更新 |
| mergeback_wip_orphan_grace_minutes | 30 | 正数（分钟） | 热更新 |

#### admin.shutdown_drain_seconds（计划性重启排水）

`admin.shutdown_drain_seconds` 双侧行为：计划性重启（supervisor 检测到 `.fenix/restart_request`）时，daemon 收到 SIGTERM 后先等，上限为本值（秒），等到期才走 terminate 收口；supervisor 的 SIGKILL 强杀等待 = 本值 + 120s。值为 0 的快速停机夹紧**仅对非规划性关停生效**：`.fenix/restart_request` 在场的规划性重启豁免该夹紧，仍按 `agents.run_drain_max_seconds`（缺省 60 秒，受 supervisor SIGKILL 等待 − 10s 收口余量上界约束）排水，不会把重启排水清零（与[故障排查](../runbooks/12-faq.md)相关条目口径一致）。非规划性关停值为 0 时不排水、秒级退出，在飞任务标记 interrupted、重启后继续做（快速停机 + resume 兜底路径）；配置大值（如 1800）则每次计划性重启等待满排水窗口，1-2 小时级 implementer/planner 在飞场景会明显拖慢重启。

#### admin.agent_model（兼容兜底与设置页口径）

设置页「系统」页签可编辑 enabled/interval_minutes/escalation_cooldown_minutes/merge_breaker_threshold/shutdown_drain_seconds 五项；`admin.agent_model` 为兼容兜底键（解析链：agents.models.self-review > agents.models.administrator > admin.agent_model > 默认网关，其中 self-review 为每日自省与框架自进化（evolution）共用的分配、未配置时继承 Administrator），设置页不提供编辑，避免与「模型分配」页签的 Administrator / Self-Review 条目双入口。`admin.self_review.*` 见「自省」页签。

#### admin.review_stall_minutes 与 admin.mergeback_wip_orphan_grace_minutes

另有两键：`admin.review_stall_minutes`（缺省 30），admin/审查类 run 的停滞看门狗阈值，按产物 mtime + CPU 双判据判定（code-fix 审查车道解耦的配套键）。`admin.mergeback_wip_orphan_grace_minutes`（缺省 30），code-fix 车道「无主陈旧 WIP」的宽限时长，超限升级 major 告警。两键均为 YAML-only。

> **关于 `narrative_*` 键**：`admin.narrative_enabled` / `admin.narrative_timeout_seconds` / `admin.narrative_model` 当前不生效（详见[治理与告警](../guides/07-governance-safeguards.md)），设置页也不再暴露；存量配置里携带这些键会按未知键忽略，不报错、不回显、不影响其余 admin 配置解析。

### .fenix/supervisor_runtime.json 运行时自报

supervisor 每次启动时原子覆写 `.fenix/supervisor_runtime.json`，供 daemon 启动自检读取：

| 键 | 类型 | 用途 |
|----|------|------|
| `sigkill_wait` | int | SIGKILL 等待窗口（秒）= admin.shutdown_drain_seconds + 120s（drain=0 时默认 60s）；daemon 启动时比对本值 ≥ drain+120，不满足则打 WARNING 提示重启 supervisor |
| `started_at` | str | supervisor 本次启动时间戳（ISO8601 UTC）；daemon 据此判定文件是否残留自此前 supervisor 进程 |
| `pid` | int | supervisor 进程自身 pid |
| `script_hash` | str | `bin/fenixd_supervisor.py` 文件内容 sha256；与磁盘版本不一致说明 supervisor 持旧代码，需重启升级 |
| `project_root` | str | 解析出的绝对项目根（`--project-root` 参数 > `FENIX_PROJECT_ROOT` 环境变量 > `Path.cwd()`）；文件缺失或不一致均提示重启 supervisor |

文件读取失败（缺字段/非 JSON）按「旧版 supervisor 进程」处理：打 WARNING，不中断 daemon 主流程。

### stale_code_selfheal（代码陈旧自愈）

本项目是自我开发的，daemon 进程持有的是启动时刻的代码副本，代码落地后进程内逻辑不自动更新，「代码陈旧」是常态而非异常。本配置节控制陈旧状态下的空闲感知自动重启：

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| enabled | `true` | bool | 热更新（下一检测周期生效） |
| idle_confirm_seconds | `600` | 正整数秒（建议 ≤ 86400，过大仅警告不拒绝） | 热更新（下一检测周期生效） |
| cooldown_window_seconds | `1800` | 正整数秒（重启计数滑动窗口） | 热更新（下一检测周期生效） |
| cooldown_threshold | `3` | 正整数（窗口内自愈重启次数阈值） | 热更新（下一检测周期生效） |
| cooldown_duration_seconds | `600` | 正整数秒（冷却锁存时长） | 热更新（下一检测周期生效） |
| self_triggered_window_seconds | `300` | 正整数秒（自触发检测窗口） | 热更新（下一检测周期生效） |
| self_triggered_threshold | `3` | 正整数（自触发 streak 升级阈值） | 热更新（下一检测周期生效） |
| max_dangling_seconds | `14400` | 非负整数秒（0=关闭悬空超时） | 热更新（下一检测周期生效） |

```yaml
stale_code_selfheal:
  enabled: true        # 关闭后不再自动触发重启，但陈旧状态与告警仍产生
  idle_confirm_seconds: 600
  # 重启冷却（evo-stale-selfheal-restart-cooldown）：冷却**无独立开关**，整体关闭
  # 走 enabled: false；五键非正整数回退缺省（`0` 不等效关闭）。经 .fenix/config.yaml
  # 配置 + 30s 热更新生效；Dashboard 面板未暴露这五键（面板只读写上面两键，
  # 保存面板不会清除本节的文件侧冷却键）。
  cooldown_window_seconds: 1800       # 窗口内自愈重启 ≥ cooldown_threshold 即进入冷却
  cooldown_threshold: 3
  cooldown_duration_seconds: 600      # 首次进入冷却起锁存 600s，期间暂停自愈触发
  self_triggered_window_seconds: 300  # 距上次重启 < 该值又判可触发 → 仅告警、不重启
  self_triggered_threshold: 3         # 连续自触发重启周期达 3 次 → critical 告警
```

语义：daemon 每 30s 检测点比对 `fenixd.py` + `core/**/*.py` 的 mtime 与进程启动 baseline，命中即置「陈旧」持续状态，除日志 WARNING 外写一条 `signal_type: stale_code`、`severity: warning` 的 escalation 告警（写入即自动标记已处理，不进人工告警横幅/待处理队列，仅运维记录页可见；状态边沿触发，单周期内不重复堆积）。当 陈旧为真 + `enabled: true` + 项目受 supervisor 托管 + 连续空闲达到 `idle_confirm_seconds`（空闲 = 无活跃 agent run（`pm_engine._active_runs` 与 `agent_runner._running_agents` 双源，后者覆盖不占 `_active_runs` 的在飞评审 run）且无 admin 处置在途任务）时，daemon touch `.fenix/restart_request`，supervisor 执行优雅重启使新代码生效；重启后新 baseline 刷新，陈旧状态自然解除。任一活跃信号出现立即清零空闲计时。未受托管的项目（`unmanaged`）不自愈：`restart_request` 无人消费，写它只会制造死信，此时仅维持陈旧告警，等待经 Dashboard「安装托管」或 `/fenix-setup` 恢复托管。自动重启引入的新代码若无法启动，supervisor 会在连续 3 次启动后 60 秒内崩溃时熔断停止拉起并落 critical 告警，不会无限重启（见[保障机制](../guides/07-governance-safeguards.md#代码陈旧自愈与启动失败熔断)）。

**重启冷却与自触发识别**（`cooldown_*` / `self_triggered_*` 五键，`evo-stale-selfheal-restart-cooldown`）：每次自愈重启都会向 `.fenix/restart_history.jsonl` 追加一条 `{"ts", "self_triggered", "self_triggered_streak"}`（超 24 小时的条目在检测点自动清理）。触发重启前先查冷却：`cooldown_window_seconds`（缺省 1800s）窗口内自愈重启次数 ≥ `cooldown_threshold`（缺省 3），**或**冷却锁存未到期（自首次进入冷却起 `cooldown_duration_seconds`，缺省 600s，锁存期内即使窗口计数因条目老化回落仍保持冷却）→ 跳过触发并清零空闲计时，首次进入时落一条 `signal_type: stale_selfheal_cooldown`、`severity: warning` 的 escalation 告警（边沿一次，不逐周期堆积）。此外，距上次自愈重启不足 `self_triggered_window_seconds`（缺省 300s）又检测到陈旧再现时判为**自触发型陈旧**：只记一条 WARNING、不写 `restart_request`（此刻重启只会延长循环），该重启周期被标记为自触发，窗口过期后由后续周期照常收尾（同一段连续空闲即触发），并按持久化规则累计 `self_triggered_streak`（窗口内延续 → streak + 1；过期重启 → 归零），streak 达 `self_triggered_threshold`（缺省 3）时升 `signal_type: stale_selfheal_loop`、`severity: critical` 告警，交人工判断是否为 evo run / 代码更新循环。冷却与自触发**无独立开关**：整体关闭即 `enabled: false`。

**悬空超时**（`max_dangling_seconds`，缺省 14400 秒 = 4 小时，`0` = 关闭）：陈旧为真却长期等不到空闲窗口（悬空）超过该阈值时，不再等全空闲、直接走规划性重启，并落 `stale_code_dangling_timeout` 告警（warning 级，进人工待处理视图，60 分钟去重）。

### self_evolution（框架自进化）

框架自身的自进化链路：跨项目扫描每日自省产物 `.fenix/todo.md`，对新增条目逐条独立回源复核 → 生成 SPEC 草稿 → 人工「同意」或开关打开后自动立项并开发至 push。本配置节控制该链路的全局行为：

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| auto_accept | `false` | bool | 热更新（下一检查点生效） |
| max_items_per_run | `20` | 整数 1..200 | 热更新（下一检查点生效） |
| spec_run_at | —（无，立项即执行） | `"HH:MM"` 或不配置 | 热更新（下一检查点生效） |

```yaml
self_evolution:
  auto_accept: false      # 打开后自动接受全部判定值得立项的条目（decided_by=auto）
  max_items_per_run: 20   # 每轮分析条目上限，超出部分留待下轮（id 未入库自然再选中）
```

两键均为**全局（用户级）键**：Dashboard 配置写入 API 对项目级作用域提交 `self_evolution` 返回 400（引导到用户级作用域修改），项目级配置文件不会被写入该键；读取侧的有效值取用户级 + 项目级合并后配置。节、键缺失或值非法（`auto_accept` 非布尔、`max_items_per_run` 非 1..200 整数/布尔混入）时回退缺省值，不使 daemon 启动失败，30s 热更新路径不受该节中断。`spec_run_at`（同为全局用户级键）：配置 `"HH:MM"` 后 evo SPEC 统一延迟到每日该时刻立项，缺省（无值/非法回退）为分析完成后立项即执行；设置页「自进化」页签「建议改进项」卡片以「立即立项 / 每日定时」模式编辑该键。

语义：仅当 daemon 为自托管（`PROJECT_ROOT == FRAMEWORK_ROOT`）时启用自进化检查点（节拍复用 `admin.interval_minutes`，缺省 5 分钟）。检查点按 Dashboard registry 逐项目判定就绪（`.fenix/self_review_state.json` 的 `last_run_at` 晚于 `.fenix/evolution/state.json` 水位，且 `.fenix/todo.md` 非空），就绪即入队；无 `evo-` 分析 run 在途时立刻以队列中全部就绪项目启动一次分析 run。分析结论与草稿落在 gitignored 的 `.fenix/evolution/`（见[文件与数据地图](10-artifacts.md)）；接受后 SPEC 名统一使用 `evo-` 前缀并进入既有流水线（见[生命周期](../getting-started/03-lifecycle.md)）。`auto_accept` 为真时，分析落地完成后对本轮全部 `pending` 条目自动走接受路径（单条失败不影响其余），无需人工点击。

### admin.code_review（周期性代码审查）

设置页「质量」页签的开关：开启后默认在每日自省时点**后 30 分钟**触发 `code-review` agent（触发时点 `run_at` 缺省＝`admin.self_review.run_at` 生效值 + 30 分钟，跨日回绕，错开午夜多车道同抢网关的限流；显式配置的合法值原样生效），审查窗口内开发 SPEC 的**产品代码**质量（框架侧 manifest 已排除测试/manifest 外文档/构建产物），问题沉淀到独立台账 `.fenix/code-review/items.jsonl`，并在项目页「代码审查」分面以可复选表格呈现（支持一键生成修复 SPEC `fix-cr-<slug>`）。审查窗口与自省**同源**：`window_start` 取 `.fenix/self_review_state.json` 的 `last_run_at`（首跑/旧格式回退 `now - 24h`），即周期口径 = `admin.self_review.run_at` 时点，二者永远同窗口、不引入漂移。该同源口径限定 `scope: window`（缺省）档，`scope: full` 全仓审查不设窗口。审查路径为两步：先 `ocr scan`（**全文件扫描**，非 diff-based 的 `ocr review`）批量扫描，再由各子代理**分片直写** `out-<run_id>-b<N>.jsonl`（每批一个分片文件，读侧一律按 N 升序聚合消费，主产物 `out-<run_id>.jsonl` 仅作兜底）；产物缺失或零有效行时整轮判失败。

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| enabled | `false` | bool | 热更新（下一检查点生效） |
| max_files | `500` | 正整数 | 热更新（下一检查点生效） |
| scope | `window` | window/full（恰为字符串 `full` 才走全仓，其余值一律回退 window） | 热更新（下一检查点生效） |
| ledger_admission | `defect` | defect/all（词表外值回退 defect 并留告警日志） | 热更新（下一轮审查落账生效） |
| stall_alert_minutes | `15` | 正整数（分钟） | 热更新 |
| run_at | 缺省＝`admin.self_review.run_at` + 30 分钟（跨日回绕） | HH:MM | 热更新（下一检查点生效） |
| full_every_days | `7` | 非负整数（天），`0` = 关闭兜底（负数/非数值回退缺省并留告警日志） | 热更新（下一检查点生效） |

```yaml
admin:
  code_review:
    enabled: false      # 是否启用周期性代码审查（缺省 false）
    max_files: 500      # 审查 manifest 上限（正整数）：大仓全量审查超限截断，避免耗时过长/烧钱
```

- `enabled` 只管**周期调度**（与 `admin.self_review.enabled` 同语义）：关闭时到达自省时点不派发 code-review run、不写任何产物；项目页「代码审查」分面的**手动触发**按钮（全仓库审查 / 当期提交审查）**不受此开关约束**：用户显式点击即执行（写 `.fenix/code_review_request.json` 文件信号，daemon 未受 supervisor 托管时拒绝并以明确文案返回）。
- 手动触发无运行中审查时返回受理；已有审查在跑时返回 409「已有审查在进行中」。
- 模型链：`agents.models.code-review` → `agents.models.self-review` → `agents.models.administrator` → `admin.agent_model` → 默认网关。
- token 归账到 `.fenix/cost/code_review_tokens.json`（与每日自省同结构，不写 STATE）。
- `stall_alert_minutes`（缺省 15）：审查 run 事中「零进度」停滞告警阈值，超时无产物进展即告警（`core/code_review.py` 的 `check_progress_stall`），非法值回退缺省。
- `ledger_admission`（缺省 `defect`）：审查发现进入台账的准入门，两档。`defect` 只入 `critical` / `major`，或 `correctness` / `security` 的 `minor`（`regression-` 回归来源豁免），`info` 与其余评判类发现在入账入口直接丢弃、只记丢弃计数；`all` 全量入账（兼容旧口径，作回滚通道）。丢弃与入账计数在项目页「代码审查」分面的「上轮入账」一行可见。与 `admin.code_review_fix.severity_batch_gate_enabled`（修复节奏门限）分工：本键管「什么进台账」，门限管「进台账的什么当天修」，互不联动。
- `full_every_days`（缺省 `7`）：全仓兜底周期（天），仅 `scope: window` 档生效（`scope: full` 本就全仓）。周期审查距上次全仓审查达到该天数（或从未全仓过，部署后首夜一次性全仓）时，本次自动改跑全仓审查，享有全仓档既有行为（快照核销清掉积压 `open`、覆盖缺口降格与续审、早退即时接管）；水位只在全仓覆盖完整收尾时推进，覆盖不完整不推进、下个周期继续兜底。`0` = 关闭兜底，周期审查只信项目页手动「全仓库审查」。设置页「质量」页签「代码质量」卡片的「全仓兜底周期（天）」数字框读写本键（`scope: full` 时禁用）。

### admin.code_review_fix（自动修复代码问题）

设置页「质量」页签「代码质量」卡片内「周期性代码审查」**下方**的「自动修复代码问题」开关：开启后把代码审查台账 `.fenix/code-review/items.jsonl` 的 `open` 条目按批（`batch_size` 条/批，缺省 20）派 `code-fix` agent 在独立 worktree 内修复并提交，框架在该 worktree 上跑回归（`verify.yaml` regression 段；首轮全量、定向重试轮只重跑失败子集），通过才 merge-back 主树并把该批 `fixed` 条目置 `resolved`；随后自驱动推进下一批直至无 `open` 条目。两路激活：审查 run 收尾（本轮产生新 `open` 条目时立即触发）+ full scan 周期兜底（间隔 `schedule.poll_interval_minutes`，缺省 30 分钟；该键为全局兜底扫描间隔，非 code-fix 专属键；覆盖 daemon 重启后续做）。幂等守卫：开关关闭 / 已有 `code-fix` 在跑 / 无 `open` 条目时不投递。

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| enabled | `false` | bool | 热更新（下一检查点生效） |
| batch_size | `20` | 正整数 | 热更新（下一次选批生效） |
| targeted_retry_max | `3` | 1–5（越界回退 3） | 热更新（下一轮定向重试生效） |
| targeted_regression | `true` | bool | 热更新（下一批回归生效） |
| night_quiet_window | `"03:00-03:15,04:15-04:45"` | 多窗 `"HH:MM-HH:MM"`（逗号/分号分隔）/ `off` / 空串（关闭） | 热更新 |

```yaml
admin:
  code_review_fix:
    enabled: false      # 自动修复总开关（缺省 false = 全链路零动作）
    batch_size: 20      # 每批修复的台账条目数（正整数，缺省 20）：批次粒度即节流阀
```

- `enabled` 缺省 `false`：关闭时不选批、不派 run、不写进度文件（全链路零动作）。
- `targeted_regression`（缺省 `true`）：批收尾回归的两段式口径：true 时链内非末批走「首轮全量 + 失败子集定向重试」、末批恒全量兜底；false 退化为每批恒全量。设置页「质量」页签可编辑。
- `night_quiet_window`（缺省 `"03:00-03:15,04:15-04:45"`）：静默窗命中时 code-fix 批收尾守卫、周期代码审查顺延、admin 唤起避让与自进化避让共用同一解析器：多窗以逗号/分号分隔，`off`/空串关闭；YAML-only，无设置页入口。
- 回归契约缺失的 **fail-closed**：项目 `verify.yaml` 无有效 `regression` 段时本批不合回、不派 run：契约整体缺失发 `verify_contract_missing` 信号、仅缺段发 `verify_regression_missing` 信号，复用既有 AI 起草通道（administrator 起草/补段后下一轮 full scan 自动续做）；进度记 `phase=blocked` 与原因。
- 回归失败处置（定向重试）：首轮回归不通过后，在同一 worktree 内定向重试最多 `targeted_retry_max`（缺省 3）轮，每轮只重跑本轮失败用例子集（失败用例 → 源码行映射失败时 fail-closed 回全量重跑；prompt 注入失败用例摘要）；耗尽后该批**现场即弃**（worktree cleanup + 放锁，不再保留现场待人工），并把该批条目写入失败保留集合（`.fenix/code-review/fix-failed.json`）防止重复派发。新 code-fix 链启动时自动释放预算内（`fail_count < FAIL_RETRY_MAX`，即 3）的失败条目重新入池重试；达到上限的条目保持跳过，一次性告警并在 `.fenix/todo.md` 登记待清理项。
- 批内零有效修复（产物行全 `skipped` 或分支无提交）不合回、不核销，防「空跑白洗 resolved」。
- `code-fix` agent 模型链复用 code-review 的 LLM 配置：`agents.models.code-fix` → `agents.models.code-review` → `agents.models.self-review` → `agents.models.administrator` → 默认网关（缺省即与 code-review 同源，显式配 `code-fix` 可独立覆盖）。
- 进度落 `.fenix/code-review/fix-progress.json`，项目页「代码审查」分面经 `GET /api/code-review/fix-progress` 呈现「已处理 done/total 条」进度条。

链路内的其余机制：

| 机制 | 说明 |
|------|------|
| 批内并行 | 同批条目 ≤ 4 个并行修复，单写者落盘分片（`out-<run_id>-b<N>.jsonl`），协议为纯提示词约束（`core/code_fix.py`） |
| WIP defer 台账 | 批修复完成但撞上主树 WIP 重叠无法 merge-back 时，条目登记 `.fenix/code-review/fix-deferred.json`（worktree / branch / tip_sha / item_ids / fixed_ids / defer_count / first_deferred_at / last_overlap 八字段）；双门预算：defer 累计 90 分钟（`DEFER_BUDGET_SECONDS`）或 6 次（`DEFER_RETRY_MAX`）先到为准，超限一次性告警转人工。defer 是**零预算语义**：不入失败档案、不烧 fail_count |
| 占用者协调 | defer 期间订阅占用分支的在飞 run 终态（subscriber=`code-fix-defer:<branch>`），占用者收工即自动重试 merge-back；无主 WIP 按 `admin.mergeback_wip_orphan_grace_minutes`（缺省 30 分钟）宽限后升级 major 告警 |
| 选批 WIP 预检 | 选批时预检候选条目路径与主树未提交改动（WIP）的重叠，重叠条目本批跳过，不派注定失败的批（`_wip_overlap_at_select`） |
| 批失败自愈 | 批失败登记 `.fenix/code-review/fix-failed.json` 的 fail_count 预算，达 3 次（`FAIL_RETRY_MAX`）一次性告警转人工；墓碑跨链续增（同条目换链不清零），新链自动释放预算内的旧记录 |
| salvage 兜底 | 修复代码已提交但收尾流程异常时，自动提交兜底（`_salvage_commit`）保全已完成修复，不整批蒸发 |
| LLM 拒绝出口 | code-fix 判定条目不值得修时可按固定理由拒绝：仅 `false_positive` / `not_worth_fixing` 两种理由（`IGNORE_ELIGIBLE_SKIP_REASONS` 白名单）会把条目置 `ignored` 终态；其他拒绝理由不核销条目 |
| 手动整链授权 | 项目页「自动修复」按钮写 `.fenix/code_fix_request.json` 信号（daemon 未托管时拒绝），随链持久化 `manual_authorized` 标记，手动触发的链不受周期开关约束，按一次完整链执行（Fenix Harness 主循环消费请求信号） |
| 回归一键转台账 | 测试回归分面「自动修复回归问题」把异常用例按 `regression-` 前缀转 code-fix 台账（category: regression-failure / error / long-test / timeout；超时条目锚定 `verify.yaml` 的 regression 配置），复发指纹自动重开（reopen） |

### admin.regression（周期性全量回归）

设置页「质量」页签的开关：开启后与每日自省**同周期**（`admin.self_review.run_at` 时点）自动执行一次全量回归，结果落到 `.fenix/regression/last-run.json`，供项目页「测试回归」分面展示。**前置条件**：项目 `.fenix/verify.yaml` 须有有效 `regression` 段（见下节），无段时周期检查点跳过（reason: not_configured），不会派发空跑。同自然日防重（独立状态文件 `.fenix/regression/state.json` 的 `last_run_date`，不复用自省/code-review 的防重状态）；与 implementer 收尾的全量套件互斥（抢占 `bin/run_full_suite.py` 的同一把主机级锁 `.fenix/full-suite.lock`，等待上限 600s，拿不到即放弃本次并记日志；同一主机同一时刻只跑一套完整测试）。

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| enabled | `false` | bool | 热更新（下一检查点生效） |

```yaml
admin:
  regression:
    enabled: false      # 是否启用周期性全量回归（缺省 false；手动触发不受此开关约束）
```

- `enabled` 只管**周期调度**（与 `admin.code_review.enabled` 同语义）：关闭时到达自省时点不派发、不写任何产物；项目页「测试回归」分面的**手动触发**按钮（「立即执行全量回归」）**不受此开关约束**：用户显式点击即执行（写 `.fenix/regression_request.json` 文件信号，daemon 未受 supervisor 托管时拒绝；项目未配置 regression 段时返回 400「该项目未配置全量回归」）。
- 周期性回归与每日自省同周期但**不依赖自省状态**：回归检查点独立判定 run_at 时点与独立防重，与自省/code-review 的先后顺序不敏感。
- 回归命令在项目根执行（cwd=项目根），超时自动中止整个进程组（`start_new_session= True` 形态，仅杀直接子进程会让 shell 派生的测试森林存活）。

### verify.yaml 的 regression 段（全量回归执行声明）

`.fenix/verify.yaml` 顶层可选 `regression` 段声明项目全量回归如何执行与如何解析结果（框架为通用开发框架，命令形态与测试目录由项目声明，框架只认 JUnit XML，跨语言事实标准：pytest `--junit-xml`、jest-junit、go-junit-report、maven-surefire 均可产出）：

```yaml
regression:
  # 必填：执行命令（shell 字符串或 argv 列表），cwd=项目根，输出 JUnit XML
  cmd: python3 -m pytest tests/ -q --junit-xml=.fenix/regression/junit.xml
  output: .fenix/regression/junit.xml   # 必填：命令产出的 JUnit XML 相对项目根路径
  timeout_seconds: 1800                 # 可选：硬超时（秒），正整数，缺省 1800；超过则中止并归为 timeout
  format: junit                         # 可选：结果格式，本次仅支持 junit 一值（缺省 junit）；其它值整段按无效处理
  long_test_threshold_seconds: 8        # 可选：长耗时用例阈值（正数，缺省 8），单用例耗时超过即计入 long_tests
```

- 缺 `cmd`/`output`、`format` 非 `junit` 或非法数值（非正数）时，`regression` 段视为无效/回退缺省：无效段按「未配置回归」处理（记 WARNING，不阻断 daemon 启动），分面显示引导态、周期检查点跳过、触发端点 400。不能把其它 format 按 junit 去解析（必然产出无解释的 parse_error）。
- `regression` 段缺省不存在 = 「未配置全量回归」，存量项目零迁移。
- 命令应幂等，产物落 `.fenix/regression/`（gitignored 运行时产物）。

### pm.dispatch.aging / pm.family

| 键 | 默认值 | 生效方式 |
|----|--------|---------|
| dispatch.aging.enabled | false | 热更新 |
| dispatch.aging.initial_wait_minutes | 30 | 热更新 |
| dispatch.aging.step_down_minutes | 15 | 热更新 |
| dispatch.aging.floor_levels | 4 | 热更新 |
| family.max_depth | 3 | 热更新 |
| family.max_width | 2 | 热更新 |

### update（自动更新）

用户级作用域（`~/.fenix/config.yaml`）：框架与 dsh-plugins 的版本发现、周期检查与一键更新（Dashboard 配置页「自动更新」页签 / `bin/fenix_update.py`）。检查自动、应用需用户确认（半自动边界）；制品形态（框架根有 `VERSION` 文件）参与自动更新，源码形态（git clone）降级为 git pull 指引。

| 键 | 默认值 | 范围 | 生效方式 |
|----|--------|------|---------|
| update.enabled | true | true/false | 热更新读取（daemon 每次到期判定时重读）；false 仅停周期检查，Dashboard「立即检查」仍可用 |
| update.interval_hours | 24 | 正数（小时） | 下次到期判定按此间隔；检查失败按指数退避（1h/2h/4h…）封顶至本值 |
| update.mirror | 缺省镜像加速（ghfast.top，失败自动回退直连） | URL 前缀串 | 仅替换制品下载 URL 的 `https://github.com` 前缀（API 域名不替换）；sha256 校验口径不变；键缺失=缺省镜像，显式 `""`=仅官方直连；gh-proxy 族需尾巴形态如 `https://ghfast.top/https://github.com` |
| update.plugins.auto_register_new | true | true/false | 新发布插件自动注册开关（`update:` 段下 `plugins:` 子段）：一键更新把「新版本根有、该 profile 旧版本根没有」的插件自动注册进每个已启用 fenix 插件的 profile，旧版本根里已有但从未注册的插件保持不装；`false` 关闭自动注册（已装插件的更新重注册不受影响）；非布尔值按缺省 `true` 处理；下次一键更新即生效（应用编排时读取） |
| update.proxy | 空串（不走代理，沿用进程环境变量） | `http://[user:pass@]host:port` | 更新的全部网络出口（版本检查、镜像探测、制品与 sha256 下载）经该 HTTP 代理发起；对下一次检查或「一键更新」编排受理生效，无需重启；仅收 http(s) 协议加必填端口，socks 不支持；代理非空且未显式选择过下载源时缺省通道切官方站点，显式选择不被改写；键缺失/空串行为一致（=不走代理） |

### 派生键

| 键 | 默认值 | 说明 |
|----|--------|------|
| stuck_threshold_minutes | 由 `agents.run_timeout_seconds` 单源派生 | stuck 判定阈值（run_timeout + 600s 宽限）；旧 `admin.stuck_threshold_minutes` 键已弃用 |

### commands / logging / dashboard

| 键 | 默认值 | 生效方式 |
|----|--------|---------|
| commands.test/build/start | `echo ...` | 重启 |
| logging.dir | `.fenix/logs` | 重启 |
| logging.level | INFO | 重启 |
| dashboard.port | 8787 | 重启 |

### hooks

SPEC 状态变化事件 hook 的订阅配置。SPEC 每次状态转换都会发布一条事件（事件类型 = 目标状态，取 11 状态枚举值：drafted/ready/reviewing/implementing/implemented/testing/verified/bug-found/blocked/done/pushed；另含项目级伪事件 `all-done`），你可以订阅这些事件，在 SPEC 进入指定状态时自动执行动作。

订阅分两级：`hooks.global`（对所有 SPEC 生效，设置页「Hook」面板配置）与 `hooks.specs.<spec 名>`（仅对该 SPEC 生效，SPEC 详情页「Hook」页签配置）。一次状态变化可同时命中多条 hook，各自独立并发执行、互不阻塞。无 `hooks` 段 = 零行为。

```yaml
hooks:
  global:                        # 对所有 SPEC 生效
    - id: h-3f9a2b               # 必填且须唯一（见下方注意事项）
      enabled: true
      events: [done]             # 订阅的事件 = 目标状态
      action: restart-daemon     # SPEC 完成 → 优雅重启 daemon 让新代码生效
    - id: h-7c1d9e
      enabled: true
      events: [blocked]
      action: shell              # 任意 SPEC 阻塞 → 自定义命令通知
      command: 'curl -s -X POST "https://notify.example.com/$FENIX_HOOK_SPEC" -d "$FENIX_HOOK_ERROR"'
      timeout_seconds: 30
  specs:                         # 仅对指定 SPEC 生效
    add-xxx:
      - id: h-9b2e4f
        enabled: true
        events: [verified, done]
        action: webhook
        url: https://example.com/hook
```

#### hook 条目键

| 键 | 默认值 | 约束 | 说明 |
|----|--------|------|------|
| id | — | 必填，全段唯一 | Dashboard 保存时自动生成；手工编辑必须自带（缺失的条目不会执行，见注意事项） |
| enabled | true | bool | false 时跳过执行，审计记 skipped、不告警 |
| events | — | 必填，非空列表 | 订阅的事件类型，取值须在 11 状态枚举或 `all-done` 伪事件内 |
| action | — | 必填，七枚举 | restart-daemon / restart-dashboard / commit / push / commit-push / webhook / shell |
| url | — | webhook 必填 | 通知地址 |
| command | — | shell 必填 | 以 `bash -c` 在项目根执行的命令 |
| message | `[fenix] hook: {spec} {event}` | commit/commit-push 可选 | 提交信息模板，变量 `{spec}`/`{event}`，未知变量原样保留 |
| timeout_seconds | webhook 10 / shell 60 | 正数 | webhook 请求超时 / shell 执行超时（超时强制终止） |
| target | `fenix-dashboard` | restart-dashboard 可选 | 兼容键（tmux 会话名当前不消费；类型校验保留，非字符串按配置非法拦截） |

#### 七种动作

| 动作 | 行为 |
|------|------|
| restart-daemon | 写 `.fenix/restart_request`，由 supervisor 按既有协议优雅重启 daemon（合并新代码后让其生效的常规手段） |
| restart-dashboard | `systemctl restart fenix-dashboard` 重启 dashboard；unit 未安装时静默 skip（环境态非故障），以端口恢复 HTTP 可服务为成功判据；60s 去抖窗口内重复触发幂等跳过 |
| commit | 项目根 `git add -A` 后按模板提交；工作区无变更记 noop 成功、不告警 |
| push | `git push` 推送当前分支到其 upstream |
| commit-push | 先 commit 后 push；commit 无变更仍 push；push 失败不回滚已产生的本地提交 |
| webhook | 向 `url` POST 一次 JSON（字段：event/spec/from_status/to_status/ts/error/frozen/hook_id/action/project），2xx 成功 |
| shell | `bash -c <command>`，工作目录为项目根，注入事件环境变量（下表），退出码 0 成功 |

shell 动作注入的环境变量：

| 变量 | 内容 |
|------|------|
| FENIX_HOOK_EVENT | 触发的事件类型（= 目标状态） |
| FENIX_HOOK_SPEC | SPEC 名 |
| FENIX_HOOK_FROM_STATUS | 前一状态（可能为空） |
| FENIX_HOOK_TO_STATUS | 目标状态（与 EVENT 相同） |
| FENIX_HOOK_ERROR | 状态携带的错误信息（无则为空） |
| FENIX_HOOK_PROJECT_ROOT | 项目根绝对路径 |

#### 执行语义与审计

hook 分发与动作执行在 daemon 后台线程进行，不阻塞状态机写入路径。动作失败（git 失败、webhook 不可达、shell 非零退出/超时等）时：写 status=failure 审计 + 运维记录页产生一条 `hook_failure` 站内告警（severity major），**不自动重试**、不做去重降噪。每次触发（含 skipped）都追加写入 `.fenix/hook_audit.jsonl`，字段与查询见[文件与数据地图](10-artifacts.md)；SPEC 详情页「Hook」页签与设置页「Hook」面板均可看「最近执行」。

经 Dashboard 保存时校验配置（events 非空且合法、action 合法、webhook 必填 url、shell 必填 command），违规直接拒绝写入；手工编辑则在触发时校验，非法记 failure 审计（不告警）。

**注意事项**：

- **id 必填且唯一**：手工编辑 config.yaml 新增 hook 时必须自带唯一 id，缺失 id 的条目匹配后不会执行，也不写审计、不告警（完全无痕）。
- **不要在 hook 动作中修改 SPEC 状态**（如 shell 里直写 STATE.md）：状态变化会再次发布事件，形成自激循环；框架不对 hook 做熔断，循环只能靠审计与告警事后暴露。
- **push / commit-push 是显式授权的自动推送**：Fenix 默认由 `/fenix-approve` 人工门禁把守推送，配置 push 类动作即表示你接受订阅范围内的自动推送，属有意为之的例外。
- 配置修改 ≤30 秒热更新生效，无需重启。

## 分级合并与热更新

配置分两级：用户级 `~/.fenix/config.yaml` 是所有项目共享的基础配置（全新安装时由 `install.sh` / `install.ps1` 从框架模板 `.fenix/config.user.template.yaml` 自动生成，模板只含注释文档、不固化默认值，未写出的键由代码默认值兜底；文件已存在时重跑安装器不会覆盖）；项目级 `<项目根>/.fenix/config.yaml`（由 `fenix-init` 生成）覆盖用户级的同名键。合并是键级的 deep merge，项目级只覆盖自己声明的键，而不是整块替换用户级配置。

热更新方面，大部分调度/预算键约 30 秒后自动生效（daemon 热加载配置）；需重启生效的键在下表中逐键标注。


## 模板值与代码缺省不一致

`.fenix/config.template.yaml`（随仓库入库的配置模板）注释已与代码缺省对齐，**实际生效值以项目 config.yaml 为准**（未配置该键时以代码缺省为准）；模板与代码缺省的残余差异仅为有意保留的开箱语义，键语义集中列出：

| 键 | .fenix/config.template.yaml 值 | 代码缺省 | 差异说明 |
|----|------------------------|---------|---------|
| admin.shutdown_drain_seconds | 0 | **1800** | 模板（fenix-init 新项目）开箱即得快速停机；存量项目未配置该键时仍按代码缺省 1800 排水 |
| 顶层 timeout_supervision | enabled: false | 以 `agents.timeout_supervision` 为准 | 顶层键仅是回退开关，`agents.timeout_supervision` 是 canonical 位置 |

**结论**：判断某个键的实际生效值，应查看项目 `.fenix/config.yaml` 是否配置了该键：配置了以配置值为准，未配置则按代码缺省。

## Dashboard 设置页与配置键映射

| 设置页面板 | 对应配置键 |
|-----------|-----------|
| 模型 / 模型分配 / 审批 | llm.providers / agents.models / gates.approve_mode / gates.promote_mode / gates.spec_review_mode / gates.start_after_scope |
| 预算 | agents.token_budget_millions |
| 验证 | verify.static_scope / verify.deps_mode（存于 config.yaml；`.fenix/verify.yaml` 契约手工编辑，不经设置页改写） |
| 并行 | agents.max_concurrent / verify.planner_max_concurrent（planner 出题节流开关 + 上限，0=不节流） |
| 质量 | verify.impl_code_review（实现阶段收尾代码质量审查开关；页签顶部的 ocr 环境探测/一键安装不写配置键）；verify.impl_code_review_timeout_sec / verify.impl_code_review_concurrency / verify.impl_code_review_effort（收尾审查三运行参数：超时秒/并发/力度，缺省 600/4/low）；verify.repo_code_review_concurrency（全仓审查并行度）；verify.impl_code_review_mode（join 裁决 gate/advisory）；admin.code_review.enabled（周期性代码审查开关）；admin.code_review.run_at（周期审查触发时点，缺省＝自省 run_at + 30 分钟）；admin.code_review.stall_alert_minutes（审查零进度停滞告警阈值，缺省 15）；admin.code_review.full_every_days（全仓兜底周期天数，缺省 7，0 关闭，仅 scope=window 生效）；admin.code_review_fix.enabled（自动修复代码问题开关）；admin.code_review_fix.batch_size（自动修复每批条目数）；admin.code_review_fix.targeted_regression（批收尾定向回归开关） |
| 提示词 | agents/ 通用层 + .fenix/agents/ 项目级 |
| 归档（归档管理 + 「真相源」卡片） | knowledge.enabled / knowledge.audit_enabled |
| 系统 | admin.enabled / admin.interval_minutes / admin.escalation_cooldown_minutes / admin.merge_breaker_threshold / admin.shutdown_drain_seconds |
| 系统·瞬断治理 | agents.transient_backoff_schedule / agents.transient_redispatch_delay_seconds / agents.transient_break_threshold / agents.transient_break_window_seconds / agents.transient_break_cooldown_seconds |
| 自进化 | stale_code_selfheal.enabled / stale_code_selfheal.idle_confirm_seconds（第一张卡片「代码陈旧自愈」）；self_evolution.auto_accept / self_evolution.max_items_per_run / self_evolution.spec_run_at（第二张卡片「建议改进项」，全局用户级键） |
| 仲裁 | arbiter.enabled（全局决策者车道开关；处置链设置在本页签内堆叠呈现） |
| 界面 | （无配置键：合并页签，主题偏好存浏览器 localStorage `fenix.theme`（三档 system/light/dark、缺省跟随系统；嵌入 dsh web 时跟随宿主并锁定，见 Dashboard 操作手册主题章节）；语言偏好存 localStorage `fenix.locale`（三档 system/zh-CN/en-US、缺省跟随系统；即时生效无需刷新，未翻译文案回退中文）。注意：界面语言只决定 Dashboard 文案与 SPEC 标题的选择档，**agent 产物语言**由 `general.locale` 决定，两者解耦，见 [general](#general) 节 |
| Hook | hooks.global / hooks.specs.<spec 名>（两级订阅，见 [hooks](#hooks)） |
| （不经设置页，YAML-only） | agents.timeout_overrides.*（按角色超时覆盖）/ agents.impl_run_budget_max / agents.verify_redo_budget / agents.run_stall_budget_enabled / agents.run_stall_budget_stalls / agents.run_stall_budget_window_minutes / agents.transient_unseal_backoff_base_seconds / agents.transient_unseal_backoff_max_seconds / agents.transient_unseal_probe_window_seconds / agents.transient_unseal_stable_window_seconds / agents.transient_unseal_release_stagger_seconds / stale_code_selfheal.max_dangling_seconds / admin.code_review.scope / admin.review_stall_minutes / admin.mergeback_wip_orphan_grace_minutes / verify.impl_code_review_lane_timeout_sec / admin.code_review_fix.night_quiet_window / knowledge.no_conflict_exempt / knowledge.audit_run_at / knowledge.escalate_after_rounds / knowledge.escalated_stale_days / knowledge.model |

## 相关文档

- [调度与治理规则](../guides/07-governance-safeguards.md) — 各预算键的运行时行为
- [Dashboard 操作手册](../guides/08-dashboard.md) — 设置页操作
- [故障排查](../runbooks/12-faq.md) — 配置改不动/不生效排查
