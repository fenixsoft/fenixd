# 三条路线走查：小改、标准闭环与存量接入

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

读完这篇你能对照三条路线的适用场景、执行模式与耗时，跟着团队书签墙分别走一遍 fast-track 小改、full 标准闭环和存量项目首个 SPEC，并知道每条路线结束时该看到什么。

全篇仍使用同一个虚构示例应用**团队书签墙**：一个内网页，成员提交链接、标题和标签，列表按标签筛选，重复链接被拒绝；同时具备页面与 HTTP 接口。下面的耗时是普通规模项目的经验区间，会随模型、仓库大小、澄清轮数与验证打回次数变化，以你实际看到的 Dashboard 时间轴为准。

## 三条路线总览

| 路线 | 做什么 | 模式 | 大约耗时 |
|------|--------|------|----------|
| 路线一：小改动 | 为团队书签墙加一个按标签筛选 | fast-track | 约 15–40 分钟 |
| 路线二：标准闭环 | 为团队书签墙加成员登录与权限管理 | full | 约 1–3 小时 |
| 路线三：存量项目首个 SPEC | 接入现有团队书签墙仓库后，先加按标签筛选 | fast-track（首个） | 约 1–2 小时（含准备） |

## 路线一：fast-track 小改（为书签墙加按标签筛选）

团队书签墙已经有列表页和查询接口，现在要加「按标签筛选」。它只改现有的一处页面与一个查询接口，不改数据结构，预期验证场景不超过 3 个，适合 fast-track。

1. 提出需求：

   ```text
   /fenix-new --fast-track 为团队书签墙加一个按标签筛选：书签列表页顶部增加标签筛选，点击标签只显示带该标签的书签，可以清除筛选回到全部；后端提供按标签过滤的查询接口
   ```

2. 澄清并确认：agent 问清标签来源、单选多选与是否分页；确认后生成 `spec/changes/bookmark-tag-filter/` 下的 proposal、design、tasks 与 `.spec.yaml`（`mode: fast-track`）。
3. 自动执行：SPEC 进入 `ready` 后，daemon 派发一个 fast-track Agent，在同一 worktree 中实现代码、设计并执行验证场景，状态依次经过 `implementing` → `implemented` → `testing` → `verified` → `done`。
4. 审批推送：运行 `/fenix-approve` 审阅差异并确认推送，状态进入 `pushed`。

常见节奏是澄清几分钟、自动 run 十几到二十几分钟、审批几分钟，合计约 15–40 分钟。

### 结束时应看到

- `spec/changes/bookmark-tag-filter/` 下有完整三文档与 `.spec.yaml`，`.spec.yaml` 的 `mode` 为 `fast-track`。
- Dashboard 项目页该 SPEC 带 fast-track 模式标记，时间轴完整；`.fenix/STATE.md` 中状态为 `pushed`，`/fenix-status` 显示已推送。
- `.fenix/verify-progress/bookmark-tag-filter/` 下有验证报告与证据：web 场景验证标签筛选与清除筛选，api 场景验证按标签过滤，均为通过。
- 主分支书签列表页出现标签筛选；点击标签只显示对应书签，点清除回到全部，HTTP 接口返回按标签过滤后的结果。
- 接下来可以走[推送之后](35-after-push.md)的归档与知识回填；如果需求变大，参考路线二。

## 路线二：full 标准闭环（为书签墙加成员登录与权限管理）

这次需求变了：团队书签墙要加成员登录与权限——成员登录后提交书签，管理员可以删除任意书签，普通成员只能删除自己的；已有书签要归属到成员，首次接入时需要一个初始管理员。它跨页面、接口与数据迁移，还要区分不同角色看到的按钮，预期验证场景超过 3 个，适合 full 标准闭环。

1. 提出需求：

   ```text
   /fenix-new 为团队书签墙加成员登录与权限管理：成员登录后提交书签；管理员可以删除任意书签，普通成员只能删除自己的；已有书签归属到成员，并保留一个初始管理员
   ```

2. 澄清与方案评审：agent 先问清登录方式、角色划分、已有书签的归属规则与删除确认交互，再生成完整 SPEC（`mode: full`）。按默认设置，方案会先经独立评审：评审通过或就地修补后进入 `ready`；评审否决则停在 `blocked` 等待你裁决，可在 Dashboard 解冻重评或修订方案，确认方案可行后再放行。
3. 实现与独立验证：daemon 先派 implementer 在独立 worktree 中实现并合回主树；随后 verifier 用本次构建的新鲜实例逐条执行场景，planner-judge 做门禁判定。验证发现缺陷时 SPEC 进入 `bug-found`，修复后重新验证，直到通过才进入 `verified` → `done`。
4. 审批推送：SPEC 到 `done` 后运行 `/fenix-approve`，审阅改动并推送，状态到达 `pushed`。

预期验证面包括：

- web 场景：未登录跳转登录页；普通成员看不到删除他人书签的按钮；管理员能看到并删除任意书签；
- api 场景：未登录访问被拒绝；普通成员删除他人书签被拒绝；管理员删除成功；已有书签归属正确。

常见耗时约 1–3 小时；如果修复循环多跑一轮或方案评审要求你裁决，时间会相应延长。

### 结束时应看到

- `spec/changes/bookmark-member-permissions/` 下产物齐全，`.spec.yaml` 的 `mode` 为 `full`。
- Dashboard 时间轴上能看到方案评审、implementer、verifier、planner-judge 的记录；若发生过打回，还能看到 `bug-found` 与重新验证的轮次。
- `.fenix/verify-progress/bookmark-member-permissions/` 的报告里，web 与 api 场景逐条列出结果与证据（页面截图、接口响应）；没有把环境故障误判成产品缺陷的失败。
- 主分支上登录、角色按钮可见性与权限校验生效；已有书签都归属到成员，初始管理员可正常登录；数据迁移结果符合澄清时确认的规则。
- 状态到达 `pushed`；后续归档与知识回填见[推送之后](35-after-push.md)。

## 路线三：存量项目首个 SPEC（接入书签墙仓库后加按标签筛选）

团队书签墙是一个已有代码和历史提交的存量仓库，第一次接入 Fenix。这条路线多了接入准备，但首个 SPEC 仍然选小需求：用最小成本验证构建、启动、就绪探针与验证链路在旧仓库上能跑通。

1. 准备并初始化：按[存量代码库接入](33-onboard-an-existing-codebase.md)写好 `CLAUDE.md`（使用 dsh 通道时补指向它的 `AGENTS.md`）、从零写好 `.fenix/verify.yaml`，确认知识索引入口；然后运行 `/fenix-setup`，用 `/fenix-status` 确认 daemon 已运行、Dashboard 项目卡片显示「运行中」。
2. 创建首个 SPEC：仍然选「为团队书签墙加一个按标签筛选」，可用 fast-track：

   ```text
   /fenix-new --fast-track 为团队书签墙加一个按标签筛选：书签列表页顶部增加标签筛选，点击标签只显示带该标签的书签，可以清除筛选回到全部；后端提供按标签过滤的查询接口
   ```

3. 确认契约与验证：首轮验证会真正走一遍 `verify.yaml` 的 `prepare` 构建、`serve` 启动实例、`ready` 就绪探针，以及 web 与 api 场景。如果构建命令写错、实例起不来或就绪探针没有鉴别力，SPEC 会停在验证环境问题上并给出提示；按提示修正 `.fenix/verify.yaml` 后让它重新验证，不要硬改状态跳过。
4. 审批推送：验证通过并到 `done` 后运行 `/fenix-approve` 推送；随后归档并回填知识。

准备通常需要 15–30 分钟（写约定与 `verify.yaml`、跑 setup），首个 SPEC 约 20–60 分钟，合计约 1–2 小时。

### 结束时应看到

- 仓库根有 `CLAUDE.md`（以及按需的 `AGENTS.md`），`.fenix/verify.yaml` 已提交且不是全注释模板，`.fenix/` 其余运行时文件未进入 git 跟踪。
- `/fenix-status` 可用，Dashboard 项目卡片显示「运行中」；项目简介已生成。
- 首个 SPEC `bookmark-tag-filter` 的时间轴与验证报告显示：实例由本次 `prepare` + `serve` 启动，web 与 api 场景均通过；没有出现契约模板态或构建环境类阻塞。
- 状态到达 `pushed`，主分支书签列表页能按标签筛选，接口按标签返回结果。
- 首个 SPEC 稳定后，可以按路线二把更大的成员权限需求交给 full 标准闭环；归档与知识沉淀见[推送之后](35-after-push.md)。
