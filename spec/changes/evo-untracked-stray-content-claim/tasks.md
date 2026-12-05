## Deliverables

```yaml
- path: core/worktree_manager/stray_wip.py
  kind: modify
- path: core/dashboard/data/adjudication_choices.py
  kind: modify
- path: core/dashboard/data/admin_stray_wip.py
  kind: modify
- path: core/dashboard/data/admin_actions.py
  kind: modify
- path: tests/test_stray_untracked_claim_register.py
  kind: new
```

## 1. 认领登记通道

- [ ] 1.1 core/worktree_manager/stray_wip.py：registry 新增 claimed_dirs 分区（路径键控，条目含 first_seen_iso/claimed_by/claimed_at），载入/落盘挂既有 registry 读写路径；untracked 盘点建档前按 claimed 目录前缀集剔除计数并在 evidence 注记「已认领登记」，归因探测与宽限/升级时钟语义零改动，既有 whitelist 脱落分区零触碰。
- [ ] 1.2 core/dashboard/data/adjudication_choices.py：照 archive_untracked_stray 选项形态新增 claim_register_untracked_stray（id/label/desc/action、spec_scoped=False、risk_tier=state-advance），登记 maintree_untracked_stray_escalated 信号桶；first_sight/stale info 信号不接线。
- [ ] 1.3 core/dashboard/data/admin_stray_wip.py 与 core/admin_actions.py：新增执行器 _exec_claim_register_untracked_stray——复用 _claim_untracked_manifest 清单解析与 _append_gitignore_and_commit 独立提交留痕先例，写 claimed_dirs 分区并把 registry 变更与提交 SHA 回填 resolve_note；core/dashboard/data/admin_actions.py 分发分支（execute_adjudication_choice 分派区）与 import 区同步。

## 2. 首现草案分类与粒度

- [ ] 2.1 core/worktree_manager/stray_wip.py：首现 gitignore 草案分类判据从「仅 spec/ 前缀」扩展——内容目录（含 .md/.html 源文件且非 `.` 前缀 tmp 目录惯例）改建议「核对归属后提交入库或认领登记」、不落「运行时产物」草案；归组粒度修复：`.` 前缀子目录优先作规范化根，构建产物草案收敛到 tmp 子目录。

## 3. 测试

- [ ] 3.1 tests/test_stray_untracked_claim_register.py：覆盖四类用例——认领执行器写分区+独立留痕提交+resolve_note 形态；认领后同路径盘点剔除并注记、未认领路径行为不变；首现草案对内容目录改建议入库/认领、对 `.` 前缀 tmp 子目录收敛粒度；白名单脱落（whitelist 分区）与归因探测既有语义回归锚（对齐 tests/test_stray_first_sight_deliverable_guard.py 先例）。