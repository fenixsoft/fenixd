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
- path: tests/test_adjudication_choices.py
  kind: modify
```

## 1. 认领登记通道

- [x] 1.1 core/worktree_manager/stray_wip.py：registry 新增 claimed_dirs 分区（路径键控，条目含 first_seen_iso/claimed_by/claimed_at），载入/落盘挂既有 registry 读写路径；untracked 盘点建档前按 claimed 目录前缀集剔除计数并在 evidence 注记「已认领登记」，归因探测与宽限/升级时钟语义零改动，既有 whitelist 脱落分区零触碰。
- [x] 1.2 core/dashboard/data/adjudication_choices.py：照 archive_untracked_stray 选项形态新增 claim_register_untracked_stray（id/label/desc/action、spec_scoped=False、risk_tier=state-advance），登记 maintree_untracked_stray_escalated 信号桶；first_sight/stale info 信号不接线。
- [x] 1.3 core/dashboard/data/admin_stray_wip.py（执行器）与 core/dashboard/data/admin_actions.py（分发分支与 import 区）：新增执行器 _exec_claim_register_untracked_stray——复用 _claim_untracked_manifest 清单解析先例，写 claimed_dirs 分区并把 registry 变更详情回填 resolve_note；认领零 git 写、零 .gitignore 追加（registry 属 .gitignore `.fenix/*` 忽略的运行时状态、无入库变更载体，_append_gitignore_and_commit 独立提交留痕先例不适用于认领，spec-review 修正）；claimed 目录前缀集按「最浅全 untracked 祖先目录」从清单归组推导（全部祖先含 tracked 文件时取该文件路径本身，禁 claim 到含 tracked 内容的祖先目录或仓库根）；分发分支（execute_adjudication_choice 分派区）与 import 区同步。

## 2. 首现草案分类与粒度

- [x] 2.1 core/worktree_manager/stray_wip.py：首现 gitignore 草案分类判据从「仅 spec/ 前缀」扩展——内容目录（含 .md/.html 源文件且非 `.` 前缀 tmp 目录惯例）改建议「核对归属后提交入库或认领登记」、不落「运行时产物」草案；归组粒度修复：`.` 前缀子目录优先作规范化根，构建产物草案收敛到 tmp 子目录。

## 3. 测试

- [x] 3.1 tests/test_stray_untracked_claim_register.py：覆盖五类用例——认领执行器写分区（零 git 写、无提交）+resolve_note 形态；认领后同路径盘点剔除并注记、未认领路径行为不变；claimed 前缀推导边界（散文件无 untracked 祖先取文件路径本身、拒绝含 tracked 内容的祖先目录）；首现草案对内容目录改建议入库/认领、对 `.` 前缀 tmp 子目录收敛粒度；白名单脱落（whitelist 分区）与归因探测既有语义回归锚（对齐 tests/test_stray_first_sight_deliverable_guard.py 先例）。
- [x] 3.2 tests/test_adjudication_choices.py：既有 maintree_untracked_stray_escalated 选项集合断言（:55-57）扩容收编 claim_register_untracked_stray——漏改则既有严格集合断言在实现落地后转红。