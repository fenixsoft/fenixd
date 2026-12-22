# 快速概览

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本页用约 5 分钟走读 Fenix 从提需求到推送的完整闭环。日常只需 `/fenix-new` 创建需求和 `/fenix-approve` 审批推送，中间的设计、实现与验证全部由 daemon 自动完成；各阶段去哪里确认进度，也在本页给出。

## 前置条件

如果这台机器还没有 Fenix Harness，先按[快速安装](22-install-quick.md)完成安装，并确认 `/fenix-status` 可用。完整依赖清单、Windows 服务化与 dsh 通道等超出快速安装的场景，见仓库 `docs/install.md`，那是面向代部署 agent 与运维的完整部署手册，不在帮助中心内。装好后在项目里执行一次 `/fenix-setup` 启动常驻 daemon，之后日常只需 `/fenix-new` 与 `/fenix-approve`。

## 步骤概览

下面各步的 `/fenix-*` 命令都在 Claude Code 的对话框里输入，不是终端命令。

### 1. 初始化（/fenix-setup）

```text
/fenix-setup
```

命令会先检查依赖是否就绪，随后创建 `.fenix/` 运行目录结构、生成项目配置 `.fenix/config.yaml`，最后启动 Fenix Harness daemon；项目尚未初始化时会自动运行 fenix-init 生成完整工程骨架，无需单独执行初始化命令。daemon 启动后常驻后台，此后所有 SPEC 的调度与 Agent 运行都由它驱动。

### 2. 创建需求（/fenix-new）

```text
/fenix-new 我要做一个用户认证功能
```

这条命令把一句自然语言想法转化成一份完整的 SPEC。框架会先与你澄清需求，再依次生成 proposal、design 与 tasks.md，分别对应需求背景、详细设计与任务清单，写入 `spec/changes/<name>/` 目录；SPEC 状态同时进入 `drafted`。

### 3. 提交就绪

设计确认后，SPEC 自动流转至 `ready`，进入调度池等待派发。这段时间可以随时打开 Dashboard 查看它的状态；服务未启动时先运行 `/fenix-dashboard`，详见[Dashboard 操作手册](../guides/08-dashboard.md)。

### 4. 自动循环

从这时起不再需要人工参与。daemon 按优先级调度池中的 SPEC，先由 **implementer**（实现者）在独立 worktree 中编写代码，再由 **verifier**（验证者）启动被测实例、执行验证场景并生成报告，最后由 **planner-judge**（门禁法官）依据报告判定验证通过与否；通过则推进，发现缺陷则自动打回修复。进度可以在 Dashboard「概览」页实时查看，也可以用 `/fenix-status` 查看状态总览。

### 5. 审批推送（/fenix-approve）

SPEC 到达 `done` 状态后，就到了全流程中唯一的人工门禁点。此时在对话框运行：

```text
/fenix-approve
```

命令会展示实现差异供你审查，确认后推送至远程仓库，SPEC 进入终态 `pushed`，生命周期结束。

## 流程概览

![Fenix 闭环与打回环示意图：上方并排的入口标签「一句想法」「一份 SPEC」「一个 worktree」「一份报告」分别指向「需求 → 设计 → 实现 → 验证」各阶段；验证发现缺陷时沿打回环返回实现，验证通过后进入推送节点，推送节点高亮标出唯一人工门 /fenix-approve；底部产物带列出需求阶段的 proposal/design/tasks、实现阶段的分支与验证阶段的报告。](../diagrams/loop-four-steps.svg)

![实现中的 SPEC 在项目台账里的样子：状态标签、fast-track 模式、任务进度条与已用时](../images/01-ledger-running.png)

## 进度查看

流程跑起来后，观察窗口按信息详细程度递增排列。各窗口的入口如下。

![SPEC 详情页顶部：项目信息、任务清单勾选进度与质量门禁卡片](../images/01-spec-detail-tasks.png)

- **状态总览**：`/fenix-status` 一句话总结 + 各 SPEC 状态表
- **SPEC 详情**：`/fenix-process <spec-name>` 查看 tasks.md 进度、运行记录、验证报告
- **Dashboard**：`http://localhost:8787` → 项目列表 → 点击 SPEC 名称查看详情

## 相关文档

- [快速安装](22-install-quick.md) — 装好框架并确认 `/fenix-status` 可用
- [核心概念与架构](02-concepts.md) — 理解闭环原理与 Agent 角色
- [生命周期与状态机](03-lifecycle.md) — 11 状态全景
- [Dashboard 操作手册](../guides/08-dashboard.md) — 图形界面操作
