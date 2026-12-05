# 提案：untracked 内容型散件的认领登记出路与首现草案分类

## Why

人类在主树进行中的内容创作会被 untracked 散件盘点判为无主散件进入信号循环：fenixd-website 的 articles/ 目录 11-28 起连续 3 日发信号（11-30 单日 3 条 info），11-29 升级唤起处置 run admin-fenixd-website-1795935887（$1.1137/337.5 秒）归档后次日同路径再现且内容增长——归档出路对持续创作被实证无效。首现提示自动起草的 gitignore 草案把内容目录误标「运行时产物目录」建议预防性 ignore（多条 evidence 在案），照抄会把正被创作的内容资产脱库；同草案对 site 构建产物更取「site/ 整目录」过粗粒度，照抄会把站点源码一并 ignore。既有裁决三选（archive/ignore/delete）对内容型散件全部错配。会话归因探测（evo-stray-untracked-session-attribution，2026-10-10 落地）对已离场的人类创作会话结构性命不中，指纹随内容演进每改一次即重置宽限，info 级信号循环无出口。

## What Changes

- **registry 认领分区（core/worktree_manager/stray_wip.py）**：stray_untracked_registry.json 新增第四分区 claimed_dirs（路径键控，仿既有分区键+持久化字段投影先例），载入/落盘挂既有 registry 读写路径；untracked 盘点建档前按 claimed 目录前缀集剔除计数并注记 evidence（「已认领登记（<时刻>）」）。
- **认领裁决选项（core/dashboard/data/adjudication_choices.py + core/dashboard/data/admin_stray_wip.py + core/dashboard/data/admin_actions.py）**：照 archive_untracked_stray 形态新增 claim_register_untracked_stray 选项（spec_scoped=False、risk_tier=state-advance），登记 maintree_untracked_stray_escalated 信号桶；执行器复用 _claim_untracked_manifest 清单解析先例，写 claimed_dirs 分区并回填 resolve_note（registry 变更详情；认领零 git 写、零 .gitignore 追加——registry 属 .gitignore `.fenix/*` 忽略的运行时状态、无入库变更载体，_append_gitignore_and_commit 的 .gitignore pathspec 提交留痕先例不适用于认领：零追加返回空提交哈希、照抄清单条目则内容目录脱库，spec-review 修正）。仅接 escalated 通道——first_sight/stale 的 info 信号维持只告警设计（收录即降噪破防的既定注记不破）。
- **首现草案分类与粒度（core/worktree_manager/stray_wip.py）**：草案分类判据从「仅 spec/ 前缀」扩展——内容目录（含 .md/.html 源文件且非 `.` 前缀 tmp 目录惯例）改建议「核对归属后提交入库或认领登记」，不落「运行时产物」草案；归组粒度修复：`.` 前缀子目录优先作规范化根，构建产物草案收敛到 tmp 子目录而非项目整目录。
- （人工步骤，登记 todo.md 不入任务书）存量处置：articles/ 待文章成文后人工提交入库；site/.tmp-build 按 11-29 既有条目补 ignore。

## Capabilities

- `specs/stray-untracked-disposal/spec.md` — ADDED：untracked 散件的认领登记出路与首现草案分类

## Impact

- 受影响模块：core/worktree_manager/stray_wip.py（registry 分区/盘点消费/草案分类与归组）；core/dashboard/data/adjudication_choices.py（选项注册）；core/dashboard/data/admin_stray_wip.py（执行器）；core/dashboard/data/admin_actions.py（分发分支）；新增专项测试；tests/test_adjudication_choices.py 既有 maintree_untracked_stray_escalated 选项集合断言扩容（认领三选项→四选项）。
- 兼容性：认领只写 registry 文件与信号 resolve_note，零 git 写、零 .gitignore 追加、不触碰内容文件本体（审计留痕=claimed_dirs 条目 claimed_by/claimed_at+resolve_note）；盘点剔除只跳过 claimed 前缀并注记，归因探测与宽限/升级时钟语义零改动；既有 whitelist「白名单脱落」分区（指纹键控、语义为 gitignore 放行路径脱落登记）零触碰——认领用独立 claimed_dirs 分区避免语义撞车；escalated 通道外零接线。
- 无 UI、无数据迁移、无配置键；直接效果：内容目录误标草案消失、构建产物草案粒度收敛、人工可在 escalated 告警上一键认领登记使同路径退出盘点面。