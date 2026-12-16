# 主树散件退场遗留处置实证：源码清单复发型告警的正解与 untrack 禁用边界

## 背景

2026-12-16 fenixd 主树 `maintree_stray_wip_stale` 第 2 度处置（指纹 731ca3728da2238b，11 文件：agents/code-fix.md、agents/fast-track.md、agents/implementer.md、agents/planner-judge.md、agents/spec-review.md、core/agent_runner/prompt_builder.py 与 5 个提示词契约测试）。归属者为主树活交互会话（当日 i18n 与提示词去项目化工作流），工作波次提交后遗留收尾 11 文件未提交，经「归因命中→解除」多轮循环后按无主重建档升级。处置按 maintree-stray-wip-sweep 页「活跃盲区与退场遗留判别」完成对账后执行提交收口。

## 结论

- 退场遗留判别锚点实证可用：daemon 日志 worktree_manager「主树散件 WIP 会话归因解除」行 ＋ 最后归因命中后长时间无再归因（本例 36 分钟）＋ 无主重建档宽限升级，三件齐即归属会话已退场、自愈不会来，零触碰只会无限滞留。
- 复发计数对源码/文档清单机械累积（本例第 2 度触发根治义务），但 `untrack_stray_wip` 对源码清单属仓库损伤仍禁用；正解 = `commit_stray_wip`（注册表选项，对该信号全形态可达）＋ 处置记录挂显式跟踪项，同时满足复发铁律「MUST NOT 仅提交收尾」。
- sanctioned 口径的 (b)「正在挡在飞车道」要件在零在飞场景不适用（平凡无冲突、提交零风险）：该要件描述的是散件挡路的触发形态，不是 commit 正解的否决条件；退场遗留判定核心是 (a) diff 完整自洽与退场实锤。
- 处置方动手前实测三件（缺一不提交）：改动面对应契约测试定向跑全绿（自洽性，本例 147 passed / 1 skipped）；无 untracked 依赖且 diff 不新增 import（import 链闭合）；STATE 全部 spec 终态（提交零冲突面）。

## 证据

- 归因时间线（.fenix/logs/fenixd.log，2026-12-16）：04:03Z–10:52Z 反复「归因到主树活交互会话」info 留痕；10:54:19Z 会话归因解除、无主重建档；11:24:32Z 宽限耗尽 major 告警（.fenix/stray_tracked_registry.json alert_history 同指纹 suppressed_count=2）。
- autostash pop 特征实锤：11 文件 mtime 同纳秒（09:16:01.752181101Z），与日志「Stash popped after merge」（09:16:01.812Z，merge add-english-titles-for-active-specs 分支）数十毫秒吻合——内容是 merge 前滞留主树的会话直改，pop 原样还原。
- 同日首轮（05:43Z，42 文件）已由前任 admin 以 commit_stray_wip 收口（05:55:24Z 执行成功日志）；本轮 11 文件是同一交互会话工作流的收尾遗留。

## 复查时机（跟踪项义务载体）

下次 `maintree_stray_wip_stale` 对源码/文档清单复发（第 3 度）时，处置方 MUST 按本条判别执行（退场遗留判别 ＋ 自洽实测三件），不允许字面执行 `untrack_stray_wip`；本条目经 distill 折叠回流 maintree-stray-wip-sweep 能力页后升级为常设指引。
