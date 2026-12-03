# 安全与隐私

> 最后更新：2026-12-03 ｜ 适用版本：≥ v0.2.30

Fenix 的自动化闭环把大量工作交给 agent，本篇回答两个自然产生的问题：**框架如何防止自动化越过你（防自批与治理闭环）**，以及**数据都落在哪、哪些会离开你的机器（数据面与外部调用边界）**。全部描述以当前代码实现为准。

## 防自批：自动化不能自己给自己放行

Fenix 闭环中所有中间环节（方案评审、实现、验证、代码审查、裁决）都由 agent 承担，但有一条设计底线贯穿全部机制：**agent 不能自己审批自己、不能自己触发推送**。

### 唯一的人工推送门

SPEC 到达 `done` 状态后不会自动合并推送，必须经 `/fenix-approve` 人工审批（快速上手的[第 5 步](../getting-started/01-quick-start.md#5-审批推送fenix-approve)）。由 `gates.approve_mode` 控制（**代码缺省 `manual`**）：`manual` 下每次推送都需要你显式批准；这是全流程中唯一无法被 agent 绕过的门——daemon 侧没有「agent 触发推送」的通道，审批信号只能来自人工执行的 `/fenix-approve`。

### 闭环内的人工半步

除推送门外，框架在几个关键节点设计了「自动化提案 + 人工确认」形态：

| 机制 | 默认行为 | 配置键 |
| --- | --- | --- |
| 推送审批 | done SPEC 必须人工批准才推送 | `gates.approve_mode`（缺省 `manual`） |
| 草稿晋升 | `manual` 档下 SPEC 草稿须人工评审晋升 | `gates.promote_mode`（缺省 `auto`，可调） |
| 方案评审门 | 起草完成的方案先经评审 agent 把关，驳回即冻结待人工裁决 | `gates.spec_review`（见[治理与保障](07-governance-safeguards.md#spec-方案评审门禁)） |

这些机制的完整清单（含门禁逃生门、冻结机制与自动恢复的边界）见[治理与保障](07-governance-safeguards.md)。要点是：**逃生门只影响框架内部流程的自动程度，不存在让 agent 跳过推送审批的配置**。

### 代码改动的可回溯性

实现 agent 的一切改动都在专属 git worktree 的独立分支上进行，合并回主树（merge-back）之前有回归门与冲突预检拦截；每条 run 的完整过程（每次工具调用、每条消息）落在 `.fenix/runs/` 的 jsonl 文件中可审计（见[文件与数据地图](../reference/10-artifacts.md)）。出问题可以按分支粒度回退——自动化不触碰无分支保护的直改路径。

## 数据落盘位置与敏感面

### 项目级（`<项目根>/.fenix/`）

| 位置 | 内容 | 敏感面 |
| --- | --- | --- |
| `STATE.md` | 全部 SPEC 状态 | 低——标题与状态元数据 |
| `runs/*.jsonl` | run 完整过程记录（提示词、工具调用、结果） | **高**——含仓库代码片段、错误输出等仓库内容副本 |
| `logs/` | daemon 运行日志 | 中——含路径、状态与错误详情，不做身份记录 |
| `config.yaml` | 项目配置 | 低——不含密钥（密钥在用户级） |
| `help_feedback.jsonl` | 帮助中心反馈（文档路径/结论/可选文字/时间戳） | 低——**不含用户身份信息**（帮助中心无登录态），且只落本地盘、不外发 |
| `admin_alerts.json` 等运行时面 | 告警与处置记录 | 中——含告警证据引用 |

`.fenix/` 整体被框架初始化时写入项目 `.gitignore`（运行时目录不入库），不会随代码仓库外泄。

### 用户级（`~/.fenix/`）

| 位置 | 内容 | 敏感面 |
| --- | --- | --- |
| `config.yaml` | 用户级全局配置，含 **LLM Provider 的 apikey** | **高**——明文密钥，文件权限沿用运行用户默认 |
| `update/status.json`、`audits.jsonl` | 自动更新状态与审计 | 低 |
| Provider 隔离目录 | 绑定 Provider 的角色的会话记录 | **高**——同 run 记录，按角色分目录隔离 |

### 敏感面操作建议

- `~/.fenix/config.yaml` 的 apikey 与 `.fenix/runs/` 的内容副本都不应进入任何备份/同步通道，除非你明确接受其泄露面。
- 排查问题时把 run jsonl / 日志片段贴给外部服务前，注意其中含有你的仓库代码内容。

## 外部模型调用的数据边界

Fenix 本身**只与 LLM 网关通信**（外加自动更新的 GitHub Release 查询），无其他遥测或外发通道。

### 会出网的数据

框架派发的每个 agent 轮次（实现者/评审者/验证者/裁决者等）都会把**提示词与工具结果**发送到你配置的模型网关：这包括任务书、被阅读的仓库代码片段、测试与构建输出、错误日志。也就是说，**参与自动化闭环的仓库内容会按 agent 阅读范围离开本机、到达你配置的 LLM 服务**。数据边界由你选择的 Provider（网关地址与账号）决定：

- 未绑定 Provider 的角色走默认通道（你安装 harness 时的既有登录/网关配置）；
- 绑定 Provider 的角色按[配置参考 · llm](../reference/09-config.md#llm)的分配走对应网关，多角色可分散到不同账号/服务商以隔离配额与故障域；
- 切换 Provider 不改变「仓库内容会发给该网关」这一事实，只改变**发给谁**。

### 不出网的数据

- 帮助中心反馈：只追加写本地 `.fenix/help_feedback.jsonl`，无任何上传。
- Dashboard API：仅绑定 `127.0.0.1`，服务在本机回环上，不经外网（远程访问需你自行建隧道）。
- 自动更新检查：只查询 GitHub `releases/latest` 的公开元数据（匿名优先，私库回退本机已有凭证且**只读使用、不落盘 token**），不上传本机数据；见[自动更新排障](../runbooks/13-self-update.md)。

## 运行用户与权限假设

- **单机、单运行用户**：fenixd 以普通用户身份运行（systemd user service 或前台进程），需要的文件系统权限是「读写各项目目录、`~/.fenix/`、框架目录与 worktree 基目录（`worktree.base_dir`）」——不要求 root，也不做提权操作。
- **git 凭证沿用宿主**：merge-back 与推送使用运行用户既有的 git 凭证链（credential helper / SSH key），框架不另存 git 凭证。
- **Dashboard 无登录态**：帮助中心与全部 Dashboard API 均无认证，安全性由「仅绑定 127.0.0.1」保证——**不要把 8787 端口直接暴露到不可信网络**；需要远程访问时用 SSH 隧道等你自己信任的通道。
- **API 路径防护**：文档/图片等文件读取端点有字符面白名单 + `resolve()` 归属校验双防线，拒绝目录穿越；这属于实现细节，对使用者的含义是「框架的文件读取面被约束在 `docs/help/` 等声明目录内」。

## 相关文档

- [治理与保障](07-governance-safeguards.md) — 全部保障机制与调度治理数值口径（审批/晋升/评审门、预算与熔断）
- [核心概念 · LLM Provider 隔离](../getting-started/02-concepts.md#llm-provider-隔离) — Provider 隔离的原理与目录布局
- [配置参考 · llm](../reference/09-config.md#llm) — Provider 分配与密钥配置键
- [文件与数据地图](../reference/10-artifacts.md) — 各数据落盘位置的完整清单
- [快速上手](../getting-started/01-quick-start.md) — 审批推送（唯一人工门）的实操位置
