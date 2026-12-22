# spec-chinese-title Spec（delta）

## MODIFIED Requirements

### Requirement: 存量回填

`scripts/backfill_spec_title_en.py` 的默认项目根 SHALL 为当前工作目录（当其下存在 `spec/changes/`），否则回退脚本所在仓库；`--root` 显式指定优先。新增 `report` 子命令 SHALL 遍历 Dashboard 注册的全部项目，只读列出各自缺少 `title_en` 或 `locale` 的活跃 SPEC（项目名、SPEC 名、缺失字段），退出码在存在缺失时为 1。跨仓库的回填写入不由本 SPEC 的实现 agent 执行（worktree 隔离，其它仓库的主树提交属人工步骤），由主会话直接补齐。

#### Scenario: 在其它项目目录下运行
- **WHEN** 在 `/path/to/other-project` 下执行 `python3 <fenix-harness>/scripts/backfill_spec_title_en.py list` 且该项目有 `spec/changes/`
- **THEN** 列出的是该项目的缺失项，而非 Fenix Harness 自身的

#### Scenario: 跨项目报告
- **WHEN** 执行 `report`
- **THEN** 输出每个注册项目的缺失清单；任一项目有缺失时退出码为 1，全部齐备时为 0

#### Scenario: 无 spec/changes 的目录
- **WHEN** 在既无 `spec/changes/` 又未传 `--root` 的目录执行 `list`
- **THEN** 回退脚本所在仓库并在 stderr 提示当前解析到的根
