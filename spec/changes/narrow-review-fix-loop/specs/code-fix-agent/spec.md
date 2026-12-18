## MODIFIED Requirements

### Requirement: code-fix agent 的写权限与产物契约

`code-fix` agent SHALL 在隔离 worktree 内修改源码并提交，逐条落盘处置结果，MUST NOT 直接写主树。agent 的写入 MUST 遵守「写入卫生」三条：

1. 默认 MUST NOT 新增注释或 docstring 行。例外仅两类：`[fenix-ignore:<item_id>]` 标记（忽略标记契约要求）；修复改变了非显然行为时允许 ≤1 行说明，且 MUST NOT 引用任何 `item_id`。
2. MUST NOT 新增或改写出 `(code-review item <id>)`、`item <12 位十六进制>` 等台账编号注记（新增注释、既有注释改写、docstring 均适用）；既有注记 MUST NOT 顺手清理（清单外改动禁令不变）。
3. 每条修复的产品代码改动（新增 + 删除行，测试 / 配置 / 文档不计）MUST ≤ 30 行；超出时 MUST 在该条结果行 `reason` 说明为何无法更小，无说明按违反处理。

- 派发 MUST 经 `worktree_manager.create(spec_name="code-review-fix", agent_type="code-fix")` 创建独立 worktree；agent 的工作目录 MUST 为该 worktree，MUST NOT 为主树。
- agent MUST 每处置完一条问题向框架注入的 out 文件（绝对路径，形如 `<worktree>/.fenix/code-review/fix-out-<run_id>.jsonl`）追加一行，字段至少含 `item_id`、`status`（`fixed` | `skipped`）、`file`。
- agent MUST 把修复提交到当前 worktree 的分支；MUST NOT 执行 merge-back（合回由框架完成）。
- agent MUST NOT 修改 `.fenix/` 下的框架运行时文件或台账 `items.jsonl`（条目状态由框架在合回成功后更新）。
- `agents/code-fix.md` MUST 明确：仅处理注入清单中的条目，不得顺手重构清单外代码；写入卫生三条作为该禁令的量化补充在同文件「写入卫生」段载明。

#### Scenario: 逐条增量落盘

- **WHEN** agent 处置完清单中第 5 条（共 20 条）
- **THEN** out 文件 MUST 已含 5 行结果，框架侧批内进度 MUST 为 5，MUST NOT 等到 20 条全处置完才落盘

#### Scenario: agent 不写主树

- **WHEN** 一次 `code-fix` run 运行中
- **THEN** 主树工作区 MUST 保持不变（无该 run 产生的未提交改动）；全部改动 MUST 落在 worktree 与其分支上

#### Scenario: 产物缺失判失败

- **WHEN** `code-fix` run 退出码为 0，但 out 文件不存在或零有效行
- **THEN** 框架 MUST 判该批失败（不合回、不置条目 `resolved`），MUST NOT 把空跑当成功

#### Scenario: 修复不夹带解释性注释

- **WHEN** agent 为一条「flock 抛 OSError 时锁文件未关闭」的发现补上 `finally: lock.close()`
- **THEN** 该提交对产品代码的新增行只有代码行，不含 `# code-review item …` 注记，也不新增多行解释注释
- **AND** 若需说明「锁对象置 None 前先关闭」这一非显然顺序，至多 1 行注释且不含 `item_id`

#### Scenario: 超限改动须说明

- **WHEN** 某条修复因调用链迁移需要改动 48 行产品代码
- **THEN** 该条结果行 `reason` 字段含「为何无法更小」的说明
- **AND** 缺该说明时批收尾卫生核查把它计为 `oversize_items` 违反

#### Scenario: 忽略标记仍是允许的写入

- **WHEN** agent 判定某条目 `skipped: false_positive`
- **THEN** 按忽略标记契约在问题行上一行写入 `[fenix-ignore:<item_id>] <理由>`，该行不计为写入卫生违反
