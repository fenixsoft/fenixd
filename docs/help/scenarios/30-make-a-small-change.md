# 小改动场景

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本文说明哪些改动不必立 SPEC、哪些适合 fast-track，并用团队书签墙的「按标签筛选」需求把小改动流程完整走一遍。

## 无需 SPEC 的改动

并不是每一次改动都值得起一份 SPEC。下面这类改动可以直接改完提交：

- 只改错别字与注释、排版或示例文本，不改任何产品行为；
- 本地实验或临时脚本，以及只在你自己的工作区里试一下的想法；
- 改动小到你自己也说不清「怎么验证它生效」，只是顺手整理一下。

直接改的代价是绕过了 Fenix 的隔离与证据链，没有独立 worktree，没有自动验证与验证报告，也没有独立评审兜底，出问题只能靠你自己检查和 git 历史回溯。

只要你动的是产品行为或团队共享的配置契约，包括接口返回与页面交互，哪怕只改几行，也建议走 SPEC 留下可查的验证记录。拿不准时，用 fast-track 跑一次的成本并不高。

## fast-track 适用条件

`/fenix-new` 会在澄清后评估需求复杂度，给出 fast-track 或 full 的明确建议，你确认后写入 SPEC 的 `mode` 字段。评估参考下面几个维度，详见[核心概念 · full 模式 vs fast-track 模式](../getting-started/02-concepts.md#执行模式对比)：

| 维度 | 适合 fast-track 的表现 |
|------|------------------------|
| 影响面 | 单点小改动，不触碰核心流程 |
| 模块数 | 改动集中在单个模块内 |
| 数据结构 | 没有数据库结构或配置结构迁移 |
| 验证规模 | 预期验证场景不超过 3 个 |

你也可以用 `--fast-track` 显式指定 fast-track，或用 `--full` 显式要求完整闭环。fast-track 把实现与验证合并为一次 Agent 调用，更快、更省 token；它失败后的恢复仍走 fast-track 收尾路径，不会自动切换成完整闭环。所以当你不确定需求是否「足够小」时，选 full 更稳妥。

以团队书签墙为例，给书签列表加「按标签筛选」只改动现有的列表页与对应的查询接口，不涉及数据结构迁移，预期验证场景不超过 3 个，正适合 fast-track。

## 示例操作

团队书签墙是内网上的网页应用，成员提交链接、标题和标签，列表按标签筛选，重复链接会被拒绝；它同时有页面与 HTTP 接口。

### 1. 提出需求

```text
/fenix-new --fast-track 为团队书签墙加一个按标签筛选：书签列表页顶部增加标签筛选，点击标签只显示带该标签的书签，可以清除筛选回到全部；后端提供按标签过滤的查询接口
```

### 2. 回答澄清问题

agent 会在起草前确认几个影响验收的点。下面是一段缩略对话：

> agent：这次改动我按 fast-track 处理。确认一下，筛选项是单选还是多选？标签从哪里来？换个筛选结果要分页吗？
>
> 你：单选，标签从已有书签的标签里汇总；不做分页，一次显示全部。

agent 的提问与输出经过缩略，你的会话措辞会不同。

如果你发现自己的回答改变了范围（比如要做多选筛选或分页），直接补充说明即可；agent 会据此调整方案，必要时也会重新评估是否仍适合 fast-track。

### 3. 确认方案与产物

澄清结束后，agent 会生成 `spec/changes/bookmark-tag-filter/` 下的 `proposal.md`、`design.md` 与 `tasks.md`，并在 `.spec.yaml` 中写下 `mode: fast-track`。SPEC 状态从 `drafted` 出发，按方案评审规则进入 `reviewing` 或直接进入 `ready`。你可以在 Dashboard 或 `/fenix-status` 看到它。

### 4. 交给 daemon 自动跑

SPEC 进入 `ready` 后，daemon 派出 fast-track Agent，在同一上下文、同一 worktree 中完成实现，设计并执行验证场景，然后给出结果；状态依次经过 `implementing` → `implemented` → `testing` → `verified` → `done`。预期验证面不大，典型场景如下：

- 页面上点击标签后只显示带该标签的书签；
- 清除筛选后恢复显示全部书签；
- HTTP 查询接口按标签参数返回过滤后的结果。

你可以用 `/fenix-process bookmark-tag-filter` 跟踪任务勾选与验证报告，或在 Dashboard 的 SPEC 详情页看时间轴与场景结果。

### 5. 审批推送

SPEC 到达 `done` 后，运行 `/fenix-approve` 审阅差异，确认后推送，状态进入终态 `pushed`。

## 预期结果

- `spec/changes/bookmark-tag-filter/` 下有 `proposal.md`、`design.md` 和 `tasks.md`（任务全部勾选）与 `.spec.yaml`（含 `mode: fast-track`）。
- `.fenix/STATE.md` 中该 SPEC 状态为 `pushed`；Dashboard 项目页显示 fast-track 模式标记与完整时间轴（`implementing` → `implemented` → `testing` → `verified` → `done` → `pushed`）。
- `.fenix/verify-progress/bookmark-tag-filter/` 下有验证报告与证据，web 与 api 场景均为通过；没有遗留的失败截图。
- `/fenix-status` 显示该 SPEC 已推送；主分支上的书签列表页出现标签筛选，点击标签只显示对应书签，HTTP 接口按标签返回正确结果，清除筛选能回到全部。
- 接下来可以继续[推送之后](35-after-push.md)的归档与知识回填，或者参考[路线走查](34-walk-through-three-routes.md)里的完整闭环路线。
