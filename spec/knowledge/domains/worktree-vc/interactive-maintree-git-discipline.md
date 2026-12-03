# 交互会话主树 git 操作纪律

<!-- knowledge: capability=interactive-maintree-git-discipline rev=1
     sources=spec/knowledge/_inbox/done/2026-11-28-uidebug-annotation-loop.md -->

本仓库常有并发 fenix 会话并行提交，wip-overlap gate hook 会以自动 stash 保护重叠 WIP：交互会话在本树做 git 操作时必须把并发会话的 stash 条目与 staged 工作视为他人所有，禁用 stash 实验。

## 规则

- 本树禁用 git stash 实验：对指定路径 `git stash push` 可能实际失败而调用方未察觉（其 stderr 不可吞——`2>/dev/null` 会把真实失败隐藏成「成功」假象），失败后的无参 `git stash pop` 会误应用并发会话的 stash@{0}，跨会话污染工作区。
- 干净基线验证（验证改动在无 WIP 干净树上的表现）改用临时 `git worktree add`，不在本树 stash/恢复。
- stash 条目归属先行：hook 生成的 stash 条目属并发会话所有，勿 drop；drop 前必须确认条目归属——merge-back 链的自动 drop 仅限框架自建条目且按 stashpop-conflict-treatment 判据（sha 栈顶核对 + 树级内容被完全取代），非本框架、非本会话创建的条目一律保留。
- 误应用并发会话 stash 后的恢复：先确认归属会话已把 staged 工作提交（reflog 定位其提交），再 `git checkout HEAD -- <误应用文件>` 还原工作区；不得用 drop/重置等破坏性手段处理他人 stash 条目。

## 代码锚点

- 框架侧 stash 治理载体：core/worktree_manager/stash_guard.py（G6 主树还原/autostash 治理 mixin）
- stash 条目自动 drop 判据：core/worktree_manager/ 与 stashpop-conflict-treatment 页（[stashpop-conflict-treatment](stashpop-conflict-treatment.md)）
- 守卫测试：tests/test_reclaim_stale_autostash.py、tests/test_stash_pop_conflict_triage.py

## 溯源

- 2026-11-28 2026-11-28-uidebug-annotation-loop（spec/knowledge/_inbox/done/2026-11-28-uidebug-annotation-loop.md） — 新建本页：并发会话仓库的交互会话 git 纪律（路径级 stash push stderr 不可吞、无参 pop 误应用他人 stash 的跨会话污染路径、hook stash 条目归属勿 drop、干净基线验证改走临时 worktree、误应用后的 reflog+checkout 恢复路径）
