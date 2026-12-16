# 第一个真实 SPEC：团队书签墙

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

读完这篇，你能完整走一遍从提出需求到审批推送的第一次 SPEC：知道该输入什么、agent 会追问什么、会生成哪些文件，以及结束后在 Dashboard 里应该看到什么。本文用虚构的示例应用「团队书签墙」贯穿演示，你的实际项目与输出会不同。

## 你要做什么（团队书签墙）

团队书签墙是一个虚构的内网小应用：成员提交链接（标题 + 标签），列表可以按标签筛选，重复链接会被拒绝；它同时有页面和 HTTP 接口，规模恰好适合用一个 fast-track SPEC 做出来。本文假设你的项目里已有可启动的页面与接口骨架（或等价的同规模小功能），并写好了 `.fenix/verify.yaml`。

## 开始之前

- 已完成[5 分钟快速安装](22-install-quick.md)，并且 `/fenix-status` 可以正常输出。
- 项目是一个 git 仓库、至少有一次初始提交；`.fenix/` 已初始化（`/fenix-setup` 跑过）。
- `.fenix/verify.yaml` 能声明如何构建、启动被测实例以及何时算就绪；写法见[验证体系](../guides/05-verification.md)。
- 打开 Claude Code 并进入项目目录。**预计耗时**：约 15–30 分钟（模型响应速度、验证轮次与你的确认节奏不同，可能有出入）。

## 第 1 步：把需求告诉 /fenix-new

**输入什么**：

```text
/fenix-new 做团队书签墙：成员提交链接（标题+标签），列表按标签筛选，重复链接被拒绝，页面和 HTTP 接口都要
```

**看到什么**：agent 不会立刻写代码，而是先澄清细节，再给出执行模式建议。示例对话如下：

```text
Agent：在起草前确认三件事——
1. 标签只能选一个，还是可以多选？
2. 重复链接按完整 URL 判断，还是忽略协议/末尾斜杠后再判断？
3. 提交后直接展示，还是需要审核？

你：标签单选；按完整 URL 去重；提交后直接展示。

Agent：这个需求集中在书签墙模块，预计 3 个验证场景（web 筛选页、api 提交、api 重复拒绝），建议走 fast-track 模式，单次运行更快更省；也可以改走 full 标准闭环。你选哪个？

你：fast-track。
```

> agent 的提问与输出经过缩略，你的会话措辞会不同。

## 第 2 步：回答澄清并确认方案

**输入什么**：

```text
确认，就按上面的回答和 fast-track 模式生成 SPEC。
```

**看到什么**：agent 依次生成需求背景、详细设计和任务清单，写入 `spec/changes/<name>/`（示例中叫 `team-bookmark-wall`），并把 SPEC 注册进 `.fenix/STATE.md`，状态先为 `drafted`。示例规模小，fast-track 通常满足跳过方案评审的条件，会直接进入 `ready`；如果你看到它先停在 `reviewing`，那是方案评审在把关，通过后会自动转到 `ready`，不需要你额外操作。

## 第 3 步：看框架自动实现与验证

**输入什么**：这一步不需要你输入，可以在等待时随时执行：

```bash
/fenix-status
```

**看到什么**：SPEC 按 `ready → implementing → implemented → testing → verified → done` 推进。例子里的团队书签墙由一次 fast-track run 完成实现与验证：页面按标签筛选走 web 场景，提交与去重走 HTTP 接口的 api 场景。你也可以打开 Dashboard 的项目详情，在「功能开发」列表点击 SPEC，查看「运行时间轴」「场景结果」等页签。

## 第 4 步：查看进度与预期产物

**输入什么**：

```bash
/fenix-process team-bookmark-wall
```

**看到什么**：`tasks.md` 的任务全部勾选、时间轴展示实现与验证过程、验证报告里的场景全部通过。示例项目里会留下这些文件：

```text
spec/changes/team-bookmark-wall/
├── proposal.md          # 需求背景
├── design.md            # 详细设计
├── tasks.md             # 任务清单（- [x] 进度）
├── .spec.yaml           # 元数据（mode 等）
├── specs/bookmark-wall/spec.md   # 能力规格
└── verification-report.md        # 验证通过后的可读报告
.fenix/verify-progress/team-bookmark-wall/
├── report.json          # 结构化验证结果
├── test_scenarios.json  # 冻结的验证场景清单
└── screenshots/         # web 场景证据（api 为响应体）
```

## 第 5 步：审批并推送

**输入什么**：

```bash
/fenix-approve
```

**看到什么**：命令展示实现差异，等你确认。确认后代码推送到远端仓库，SPEC 状态进入终态 `pushed`；如果你暂时不想推送，可以不确认，SPEC 会留在 `done`。如果仓库还没有配置远端，推送会失败，可以先 `git remote add origin <地址>` 再重试。

## 结束时应看到

- `/fenix-status` 显示 daemon 运行中，团队书签墙的 SPEC 处于 `pushed`（暂缓审批时是 `done`）。
- `spec/changes/team-bookmark-wall/` 下文件齐全，`tasks.md` 的任务全部勾选。
- Dashboard 项目详情里能看到该 SPEC；时间轴有实现与验证节点，「场景结果」全部通过，「失败截图」为空；文档弹窗里的「验证报告」可读。
- `.fenix/verify-progress/team-bookmark-wall/` 下存在 `report.json` 与 `test_scenarios.json`。
- 确认推送后，远端仓库能看到这笔提交。

## 你的输出会不同

**你的输出会不同**：SPEC 名称、文档内容、场景数量和对话措辞都会随需求与项目变化，上面展示的只是团队书签墙示例的典型形态。agent 的提问与输出经过缩略，你的会话措辞会不同。模型响应速度、验证轮次与你的确认节奏也会影响耗时；顺利时大约 15–30 分钟。想理解这些步骤背后的原理，可以接着读[核心概念](02-concepts.md)和[生命周期](03-lifecycle.md)；遇到卡点查[FAQ](../runbooks/12-faq.md)。
