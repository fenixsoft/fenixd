<!-- knowledge: capability=cli-process-report rev=2 origin=prehistoric sources=git:44e1443ba-..2026-09-02 -->

# SPEC 进度 CLI 报告

`bin/fenix_process.py` 产出单个 SPEC 的详情报告，是 `/fenix-process` 的数据源。

## 现行规则

- 用法：`python3 fenix_process.py <spec-name>`，输出面向 LLM 分诊的 TUI 报告。
- 主数据源与 Dashboard 同源：共用 `core/dashboard/data.py` 的 `spec_detail()`（即 `/api/specs/<name>` 同一份组装），禁止另写一套读取口径。
- 额外补充 `spec_summary` 的预算三字段与 worktree 检查结果。
- 脚本只做机械拼装事实数据；「需要关注」分诊由执行 skill 的 LLM 依据报告内容现场判断，脚本不给结论。
- 报告字段以 Dashboard API 同形为契约，两侧数据不一致视为读侧缺陷。
- SPEC 缺失查找口径：脚本按活跃 STATE.md 查找目标 SPEC，条目不在（软删除/已迁出）时报「未找到」并以退出码 1 结束；同名 Dashboard 详情 `/api/specs/<名>` 此刻仍返回 200（归档目录回读）——两侧查找口径不同，属既定行为差异不是读侧缺陷。

## 溯源

- 2026-09-02 史前复原（git:44e1443ba-..2026-09-02） — 迁移期已存在的基础规则
- 2026-12-16 orphan-spec-superseded-by-head-abandon-path（spec/knowledge/_inbox/done/orphan-spec-superseded-by-head-abandon-path.md） — 折叠实测行为：软删除后脚本按活跃 STATE 查找报「未找到」退出码 1，与 Dashboard 详情 200 墓碑回读的口径差异入页。注：本页 origin=prehistoric，marker sources 仅接受 git 区间锚点，本轮溯源以本行为准未追加 done/ 路径
