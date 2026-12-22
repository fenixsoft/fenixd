# maintree_stray_wip_stale 第 8 度复发：活跃用户主树直改 WIP 的再升级噪音（2026-11-17）

## 结论（当前事实）

- **本次告警是误报噪音，清单为真实用户 WIP**：14 个 tracked 文件改动自述「2026-11-16 用户需求/指令」（DshNewSessionButton 图标化、SPEC 列表配置钮、台账列宽双档、evolution 异步 accept 等），是用户经 dsh web 会话直改主树的在途工作，不是无主陈旧散件。
- **两个裁决选项均不可执行（硬约束）**：
  - `commit_stray_wip` 必断链：`core/dashboard/static/src/pages/overview/components/ProjectTable.tsx` import `@/hooks/useMediaQuery`、`core/dashboard/static/src/pages/projects/list.tsx` 与 `DshNewSessionButton.tsx` import `@/components/DshIconButton`，这两个新文件均 untracked 且不在信号清单内；只提交清单内 tracked 文件会产生 HEAD 断链提交（verify 链与新 worktree 播种即坏）。
  - `untrack_stray_wip` 对源码清单属仓库损伤（`git rm --cached` 出库真实源码 + ignore 吸收 = 不再版本控制）。
- **本次处置＝零触碰 + 显式跟踪项收口**（合规于 iron rule 10 的第三出口）：未执行任何 git 写；开工前后 `git status --porcelain` 哈希一致。
- **复发计数**：同文件 maintree_stray_wip_stale 已 8 度处置（历史 7 轮）。第 1–7 轮全部由归属者自行提交自愈，零轮实际执行清单提交或 untrack——与 worktree-vc 能力页记载的复发噪音形态完全一致。

## 根因（框架侧缺口，待立项）

1. **「归因出现→消失」转换再升级**：会话归因命中轮把指纹计时条目整体出册并销毁升级标记（同指纹一次性去重失效）；会话退场后的无主分支以当轮时刻重新建档、重起算 30 分钟宽限，于是同一副本 WIP 每次会话开合都烧一条 admin run。
2. **dsh web 结构性归因盲区**：dsh 每消息一次性 `claude -p` 执行形态使「worktree 分支 diff」与「主树活交互会话」两探测源在告警时点确定性零命中——最需要归因的形态恰是归因器看不见的形态。
3. **缺第三处置出口**：注册表只有 commit / untrack 两选项，对「活跃用户源码 WIP」既不能提交（断链）也不能出库（损伤），只能由 admin 自由裁量零触碰。

## 建议立项（供下一轮 distill / self-review 评估）

- 方案 A（最小）：归因命中清计时时**保留升级标记**，仅内容指纹变化才清除；归因消失轮重建档时继承原 first_seen。
- 方案 B（补充）：检测到活跃 dsh web 会话（进程级，不依赖 per-message 探测）时，对同指纹告警设冷却窗口或降级 info。
- 方案 C（出口补齐）：注册表新增 `track_stray_wip`（活跃用户 WIP 留痕跟踪，零触碰收口），使 admin 不必每次自由裁量。
- 三者可合并为一个小 spec；证据：本文件 + `.fenix/admin_alerts.json` 指纹 179403198762b93c + 2026-11-16 同型 inbox 条目。

## 跟踪项（显式）

- **跟踪载体**：本 pending 文件 + agent 记忆 `fenixd-maintree-stray-wip-refire` + 处置记录 `admin_disposition-admin-fenix-harness-1794854284.json`。
- **复查时机**：2026-11-18 daily self-review 窗口（读取 todo/knowledge）与下一轮 knowledge distill 消费本 pending 条目时做立项评估；若 2026-11-18 24:00 前未立项、而同形态第 9 度再告警，下一度 admin 处置 MUST 改为 `escalate=true` 转人工，并在 recommended_action 中点名本跟踪项失效。
- **绊线精确口径（2026-11-17 第 10 度处置消歧）**：`escalate=true` 的触发条件是「**同型告警发生于 2026-11-18 24:00（本地时区）之后**且届时仍未立项」——期限之前的同型再告警（含第 9/10 度）维持零触碰+跟踪项收口，不提前烧人工注意力；期限后首度同型告警 MUST escalate 并点名本跟踪项失效。

## 第 10 度再告警续记（2026-11-17 04:23Z，指纹 b2409791a7c421ad，16 文件）

- 同一活跃工作流延续并扩面：新增 core/evolution.py 与 core/dashboard/routes/evolution_routes.py（evolution 异步 accept / push 后台化改造，diff 注释自述「2026-11-16 批量同意超时事故引入」）及配套测试，叠加既有图标钮/窄宽度波/CLAUDE.md-SKILL.md 原型交付地址重构。
- mtime 波次：4 文件 2026-11-17 10:51:22 +0800 同秒批量重写、CLAUDE.md/SKILL.md 11:50 编辑——first_seen（11:53+0800）前仍在活跃编辑，活跃工作流实锤。
- 上轮在场 dsh web 会话本轮已退场 → 「归因出现→消失」转换再升级子形态第 3 次实证；两裁决选项断链/损伤反证均再证成立；track_stray_wip 提案仍未被注册表采纳（第 3 次回填 suggested_choice）。
- 绊线状态：未立项属实，但告警发生于期限前 → 本轮零触碰+跟踪项收口合规；escalate 武装至期限后首度同型告警。

## 第 11 度续记（2026-11-20，first_seen 2026-11-19T22:51:28Z，同指纹 b2409791a7c421ad，16 文件）——绊线正式触发

- **期限判定**：本次告警发生于 2026-11-18 24:00（本地）之后（first_seen＝2026-11-20 06:51:28+0800）且截至处置时仍未立项（spec/changes/ 无对应 spec，本 pending 提案滞留 3 天未被 distill/self-review 消费）——绊线两条件齐备，**按第 10 度消歧口径正式触发**。
- **本度处置＝escalate=true 转人工（预授权口径兑现，不再零触碰收口）**，跟踪项失效宣告：零触碰+跟踪项出口在 9/10/11 三度已耗尽其耐心窗口，后续同型告警在人工完成 WIP 定归宿或立项前，须先核查人工是否已处置，勿机械复用零触碰、也勿在已立项后重复 escalate。
- mtime 重写成因本轮实证归档：2026-11-19 晚间 merge-back autostash 循环 5 次触碰主树 WIP（daemon log 20:35/21:11/21:19/21:52/22:44Z "Autostashed tracked changes before merge"），22:44:40Z pop 批量重写 16 文件 mtime（2026-11-20 06:45:10+0800 同秒）——内容指纹不变、diffstat 恒 783+/182-、diff 为前向真实功能工作（dashboard.ts acceptEvolutionItemAsync 自述注释，HEAD 未吸收）。WIP 长期滞留与 merge-back autostash 循环互相纠缠＝每次实现分支合回都重演触碰。
- **人工待决事项**：① 16 文件 WIP 归宿三选一——认可收编（git add 须连同 4 个 untracked 依赖 DshIconButton.tsx/useMediaQuery.ts/overviewLedgerNarrowColumns.test.mjs/specListConfigButton.test.mjs 防断链后提交）/ git stash push -u 暂存 / 确认弃置（不可逆须先核实）；② 本文件方案 A/B/C 立项评估（归因命中保留升级标记 / 活跃 dsh 会话冷却窗 / 注册表新增 track_stray_wip）。

## 第 12 度续记（2026-11-20 19:27:57Z 告警，first_seen 18:53:56Z，同指纹 b2409791a7c421ad，16 文件同清单）——升级在途期间零触碰续记

- **人工状态核查（本度先查项，非机械零触碰）**：第 11 度 escalate 记录 `escalated: true` 仍在 admin_alerts 人工队列 pending（choice_id=null）；spec/changes/ 仍无方案 A/B/C 类立项、本 pending 文件未被 distill 消费；16 文件 WIP 未被人工提交或 stash（归宿三选一未决）。
- **本度处置＝零触碰 + 本跟踪项续记**，escalate=false：升级通道已被第 11 度占用，重复 escalate 只会再造一条平行人工待决噪音；两裁决选项断链/损伤反证第 4 度实证（ProjectTable.tsx `import { useMediaQuery } from '@/hooks/useMediaQuery'`、list.tsx/DshNewSessionButton.tsx import untracked DshIconButton 均在当刻 diff 中）。
- **噪音机制再证（新增实证）**：2026-11-20T18:28:49Z worktree_manager "Autostashed tracked changes before merge"（与 merge 提交 d8907f1e1 02:28:49+0800 同刻）后 16 文件 mtime 同秒批量重写（02:29:20+0800）；daemon 于 02:39/02:52+0800 重启 → first_seen/告警去重注册表内存态清空 → 重建档 18:53:56Z 重起算 30 分钟宽限 → 19:27:57Z 再告警。即「daemon 重启重置宽限」与「转换再升级」双机制叠加的第 4 次实证；diffstat 恒 783+/182-＝内容自第 10 度以来零变化。
- **强归属实锤（本度复核）**：diff 前向真实功能工作自述仍在（原型交付地址机器相关重构 = 从项目 CLAUDE.md 抽往用户级约定，与用户级 CLAUDE.md 现行「原型访问地址」段互证；evolution 异步 accept 改造；窄屏适配组件波）。
- **待决事项不变**（供人工一并裁决）：① 16 文件归宿三选一（收编须连同 4 个 untracked 依赖 DshIconButton.tsx/useMediaQuery.ts/overviewLedgerNarrowColumns.test.mjs/specListConfigButton.test.mjs 防断链）；② 方案 A/B/C 立项评估。
- **后续同型处置口径（重申并细化）**：人工队列 pending 期间的同型再告警一律零触碰 + 续记本文件收口（escalate=false），不重复 escalate、不代三选一；人工完成归宿或立项后，同型告警按裁决结果消费本文件，归属者提交自愈路径不变。
