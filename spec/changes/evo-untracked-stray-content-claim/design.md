# 设计：untracked 内容型散件认领登记出路

## 背景

untracked 流已有归因探测（evo-stray-untracked-session-attribution，2026-10-10）与白名单脱落登记（whitelist 分区，指纹键控），但对「人类已离场的内容创作会话」结构性失明：归因零命中、指纹随内容演进持续重置宽限，info 级信号循环无出口；既有三选（archive/ignore/delete）分别被实证无效、方向性错误、不可逆。条目原建议的两个锚点经核查修正：① 既有 whitelist 字段是「白名单脱落」登记（stray_wip.py:169-180，指纹键控），写认领条目会撞车——须新分区；② 会话归因已存在，不重复建设。

## 方案

1. **claimed_dirs 分区**：registry 结构仿既有分区键+持久化字段投影先例（stray_wip.py:162/:176 形态），路径键控（目录前缀集），条目字段 first_seen_iso/claimed_by/claimed_at；载入挂 _load_untracked_registry（:2247-2375），落盘挂既有持久化收尾（:2405-2445）。
2. **盘点消费**：_untracked_stray_entries（:1506）或 _untracked_signal（:1616）建档前按 claimed 前缀集剔除，evidence 注记「已认领登记（<时刻>）」；不 pop 计时条目以外的状态，归因探测与时钟语义不动。
3. **裁决选项与执行器**：adjudication_choices.py 照 _ARCHIVE_UNTRACKED_STRAY（:231-241）形态新增（id=claim_register_untracked_stray、risk_tier=state-advance、spec_scoped=False），桶 :563-571 追加；执行器 _exec_claim_register_untracked_stray 复用 _claim_untracked_manifest（:1164）解析清单，写 claimed_dirs 分区后回填 resolve_note——认领零 git 写、零 .gitignore 追加（registry 为 .gitignore `.fenix/*` 忽略的运行时状态、无入库变更载体，_append_gitignore_and_commit 的 .gitignore pathspec 提交先例不适用：零追加返回空提交哈希、照抄清单条目则内容目录脱库，spec-review 修正）；claimed 目录前缀集从清单文件路径归组推导——逐条取「最浅全 untracked 祖先目录」（复用首现归组判据，stray_wip.py:2052-2068），全部祖先含 tracked 文件时取该文件路径本身，MUST NOT claim 到含 tracked 内容的祖先目录或仓库根（防遮蔽真实无主散件）；分发分支落 core/dashboard/data/admin_actions.py:3571-3587 区段与 import 区（:3413-3436）。
4. **草案分类与粒度**：_write_first_sight_alert 的 is_deliverable_dir 钩子（:2101）扩展内容目录判据（含 .md/.html 源且非 `.` 前缀 tmp 惯例→建议提交入库/认领登记，不落草案）；归组（:2050-2069）以 `.` 前缀子目录优先作规范化根。

## 兼容性与风险

- 认领过宽会遮蔽真实无主散件：缓解——入口仅 escalated（人工已见告警后主动触发）、路径键控且条目载 claimed_by/claimed_at 可审计、resolve_note 留痕可回溯撤销。
- 草案判据误判（内容目录被当产物）→ 仍走旧草案，保守方向安全；粒度修复使草案只会更窄不会更宽。
- info 信号不接裁决桶维持既定降噪设计（admin_monitor.py:463-467 注记）。
- 存量处置（articles/ 成文入库、site/.tmp-build 补 ignore）为人工步骤登记 todo.md，不入任务书。