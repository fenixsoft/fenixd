<div align="center">

# Fenix Harness

Harness 中立的自动化软件开发循环框架：把一句自然语言需求，变成经过真实测试验证、可上线的代码。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](#许可证)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20Windows-lightgrey)](#环境要求)
[![Release](https://img.shields.io/github/v/release/fenixsoft/fenix-harness)](https://github.com/fenixsoft/fenix-harness/releases)

[快速上手](#快速上手) · [为什么是 Fenix Harness](#为什么是-fenix-harness) · [界面速览](#界面速览) · [工作原理](#工作原理) · [完整文档](docs/help/README.md) · [FAQ](docs/help/runbooks/12-faq.md)

</div>

![Fenix Dashboard 跨项目概览：所有项目的进度、花费与告警实时可见](docs/images/dashboard-overview.png)

---

## 为什么是 Fenix Harness

把写代码交给 AI 之后，团队通常会撞上两面墙：

- **效率墙：AI 只给「写代码」这一格按了快进键。** 发一段 Prompt，等代码回来，逐行检查，补一轮指令，再等。编码确实快了，但需求澄清、进度对齐、结果验收一个环节都没少，你还是整条链路上的串行瓶颈。
- **质量墙：先快后崩。** 起步像梦，一个月 40 万行代码；梦醒之后，每个新功能平均破坏三个旧功能，修复挤占开发，速度断崖式下跌。AI 批量生成的未经审查的架构决策（代理债务）分散而隐性，靠事后 diff 审查抓不住。

Fenix Harness 的诊断是：两堵墙同源，**没有事实源，所以慢；没有闸门，所以崩。** 于是它把答案做成一个闭环：

| 你的困境 | Fenix Harness 的答案 |
|------|------|
| 需求在角色之间翻译四次，每次都损耗 | **SPEC 事实源**：一句话澄清为 proposal / design / specs / tasks，验收标准先于实现冻结，定义一次，处处执行 |
| 押注某次生成的运气 | **循环收敛**：实现 → 独立验证 → 带证据打回，预算熔断约束轮次。质量由收敛保证，不靠运气 |
| 约束全靠 Prompt 自觉，影响倾向但不保证结果 | **确定性闸门**：零 LLM 引擎逐断言执行、交付物对账，二元裁决。通过或不通过，不依赖模型配合 |
| 等待与债务藏在黑盒里 | **文件即状态 + 实时 Dashboard**：全部状态落在仓库文件，每 2 秒刷新的可视化让等待、花费、卡点无处藏身 |

这不是概念验证。**本仓库就是 Fenix Harness 的第一个用户：600+ 个 SPEC 已由它全自动走完「实现 → 验证 → 打回修复 → 推送」，fast-track 模式下单个需求从立项到推送常见只要 6–46 分钟。**

## 特性一览

| 特性 | 说明 |
|------|------|
| **规格驱动开发（SDD）** | 需求澄清为 proposal / design / specs / tasks 四件套，验收标准先于实现冻结存档 |
| **闭环验证** | 规划测试场景 → 零 LLM 引擎执行（web=真实浏览器 / api=HTTP / cli=进程）→ 带证据链裁决，未过原地打回 |
| **多 Agent 协作** | 14 类 Agent 角色按状态机接力；简单需求走 fast-track 单 Agent 直达 |
| **文件即状态** | `.fenix/STATE.md` 是唯一状态真源，无数据库、无外部服务，天然可恢复 |
| **预算与熔断** | 循环次数与花费全部有上限，耗尽即停靠等人工，绝不无限重试 |
| **唯一人工门禁** | 全自动推进到 done，只有推送前需要你审批（`gates.approve_mode: auto` 时连这一步也可自动） |
| **跨项目 Dashboard** | 浏览器实时监控所有项目的 SPEC 进度、告警与花费，默认 :8787 |
| **双执行通道** | Agent 默认跑在 Claude Code 上，可整体切换 DSH harness，进程边界协议统一 |

## 界面速览

[Fenix Dashboard](docs/help/guides/08-dashboard.md) 让整个闭环实时可见。跨项目概览见顶部大图；下面三张，对应三条核心机制在真实运行中的样子：

**SPEC 台账（每条需求一行）**：状态、执行模式（fast-track / full）、验证通过数、端到端耗时。哪个 6 分钟推送、哪个卡在验证，一眼可见。

![Fenix Harness 项目页：SPEC 台账](docs/images/dashboard-project.png)

**回归闸门（全量测试常驻运转）**：失败用例带文件行号置顶，一键进入自动修复循环；回归不绿，不得合回主干。

![测试回归页：全量用例一览，失败置顶可一键自动修复](docs/images/dashboard-verify.png)

**审查车道（代理债务记账偿还）**：全仓代码审查沉淀为台账，按严重度分级、批量修复，直到清零。

![代码审查页：审查台账清零状态](docs/images/dashboard-codereview.png)

> 截图摄于 2026-11-28 的真实运行实例。

## 快速上手

### 环境要求

| 依赖 | 版本 | 说明 |
|------|------|------|
| Python | 3.10+ | 运行守护进程 |
| git | 任意 | worktree 隔离与分支管理 |
| Claude Code CLI | 任意 | Agent 执行载体（也可切换 DSH 通道） |
| systemd | Linux | 守护进程托管（Windows 走 PowerShell 安装链） |
| Node.js | 18+ | 仅源码构建 Dashboard 前端需要（release 包内置预构建版） |
| Playwright | 任意 | 仅 web 类项目的浏览器验证需要 |

### 安装

```bash
git clone https://github.com/fenixsoft/fenix-harness.git
cd fenix-harness
bash install.sh          # Windows 用 install.ps1
```

`install.sh` 会检查并补齐 Python 依赖，把 10 个 `/fenix-*` 命令软链到 `~/.claude/skills/`。框架代码只保留这一份，你的项目通过软链接引用它，升级框架只需更新本仓库。

### 三步跑通第一条闭环

在你的项目目录里打开 Claude Code 会话：

```bash
/fenix-setup                     # 1. 初始化：生成工程骨架，安装并启动守护进程
/fenix-new "添加用户登录功能"     # 2. 提需求：随后全自动完成评审、实现与验证
/fenix-approve                   # 3. 审批：确认 done 的 SPEC 后推送到远程分支
```

期间随时查看进度：

```bash
/fenix-status          # 所有 SPEC 状态总览、守护进程健康、阻塞检测
/fenix-process <name>  # 单个 SPEC 的详细进展
/fenix-dashboard       # 浏览器实时监控（跨项目聚合，默认 :8787）
```

> [!TIP]
> 界面类大改动可先跑 `/fenix-prototype "登录页改版"`：生成高保真 HTML 原型，在浏览器里批注迭代到你认可，再立项实现。

## 工作原理

一条需求的完整旅程：

```mermaid
flowchart LR
    A["/fenix-new<br/>需求澄清 → SPEC"] --> B["方案评审门"]
    B --> C["实现<br/>隔离 git worktree"]
    C --> D["独立验证<br/>零 LLM 引擎"]
    D -- "未通过：带证据打回" --> C
    D -- 通过 --> E["done<br/>人工审批 → 推送"]
    B -- "方向性风险" --> F["blocked<br/>转人工裁决"]
```

**SPEC 状态机。** 每个需求是一个 SPEC，从 `drafted` 到 `pushed` 的每一步都受合法转移表约束，状态写在 `.fenix/STATE.md`。验证不过就原地打回 `implementing`（连续 3 轮未过则熔断转人工）；评审否决、预算耗尽、merge 冲突等无法自愈的情形一律停靠 `blocked` 并告警。框架不会半路丢弃一个 SPEC，要么推到终点，要么带着明确证据停下来等你。完整 11 状态全景见[生命周期与状态机](docs/help/getting-started/03-lifecycle.md)。

**三步验证流水线。** 规划 Agent 把验收标准翻译成结构化测试场景（存档冻结，防止修复轮偷偷放水）→ 零 LLM 的确定性引擎逐断言执行 → 裁决 Agent 给出带证据链的结论，每个失败必须归因（产品缺陷 / 测试缺陷 / 环境抖动）。被测应用如何构建、何时算就绪，由项目根的 `.fenix/verify.yaml` 声明式描述。细节见[验证体系](docs/help/guides/05-verification.md)。

**守护与自愈。** PM Engine 按优先级、依赖与预算调度全部 Agent；轻量监视器检测到困境先自动处置，处置不了交仲裁车道裁决，仍不行升级为人工告警。后台另有两条质量车道常驻：周期性代码审查沉淀台账，缺陷修复车道按批修复、全量回归通过才合回主干。规则与机制见[治理与保障](docs/help/guides/07-governance-safeguards.md)。

## 文档

完整目录见 [docs/help/README.md](docs/help/README.md)（35 篇专题，与 Dashboard「帮助」中心一致）。最常用的几篇：

| 文档 | 什么时候读 |
|------|-----------|
| [快速上手](docs/help/getting-started/01-quick-start.md) | 第一次使用，5 分钟跑通端到端流程 |
| [核心概念与架构](docs/help/getting-started/02-concepts.md) | 想理解闭环原理、Agent 分工与执行模式 |
| [快速安装](docs/help/getting-started/22-install-quick.md) | 在干净的 Linux / Windows 机器上 5 分钟装好 |
| [CLI 操作手册](docs/help/reference/04-cli.md) | 查每个 `/fenix-*` 命令的参数与行为 |
| [配置参考](docs/help/reference/09-config.md) | 想调预算、模型分配、审批模式等全部配置 |
| [文件与数据地图](docs/help/reference/10-artifacts.md) | SPEC 卡住了，想查状态文件与运行产物 |
| [FAQ 与故障排查](docs/help/runbooks/12-faq.md) | 按现象定位根因与处置 |

## 常用配置

分级配置：用户级 `~/.fenix/config.yaml` 与项目级 `.fenix/config.yaml` 深度合并（项目级优先），改动 30 秒内热更新。最常调的几个键：

```yaml
project:
  type: web              # web / cli / library / api，决定验证形态
agents:
  max_concurrent: 2      # Agent 并发上限
gates:
  approve_mode: manual   # manual=推送前人工审批 / auto=done 后自动推送
```

全键说明与分级合并规则见[配置参考](docs/help/reference/09-config.md)；Dashboard「设置」页可对受管配置做可视化编辑。

<details>
<summary><strong>项目结构</strong>（点开查看）</summary>

```
fenix-harness/
├── fenixd.py               # 守护进程主入口
├── core/                   # 核心模块：状态机 / PM Engine / AgentRunner / 验证引擎 / Dashboard 等
├── agents/                 # 17 个 Agent 角色提示词模板（14 类运行时角色，角色全景见 docs/help/getting-started/02-concepts.md）
├── skills/                 # 10 个 /fenix-* Claude Code 命令
├── dsh-bundle/             # DSH harness 适配层与事件投影
├── docs/help/              # 用户帮助文档（35 篇）
├── bin/                    # supervisor / Dashboard 启动等辅助脚本
├── templates/              # 工程骨架模板
├── schemas/spec-driven/    # SPEC 生成模板与指令
└── tests/                  # 单元测试
```

</details>

## 贡献

欢迎 Issue 与 PR。框架自身的演进也由 Fenix Harness 驱动：功能建议请开 Issue，或在本仓库会话里直接 `/fenix-new` 立项。

## 许可证

MIT
