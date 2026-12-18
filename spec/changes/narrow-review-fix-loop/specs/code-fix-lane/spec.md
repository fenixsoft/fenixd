## ADDED Requirements

### Requirement: 修复写入卫生核查

修复批收尾（产物硬门之后、合回判定之前）SHALL 对该批分支 `<base>..<tip>` 的非 merge 提交做一次写入卫生扫描，产出三项指标并留痕；本核查 MUST NOT 阻断合回、MUST NOT 触发重试（阻断 / 重试留待基线观察后另立 SPEC）：

- `hygiene_comment_lines_added`：产品代码文件（排除 `tests/`、`*.md`、`.fenix/`、构建产物目录）新增行中的注释 / docstring 行数（启发式：`#`、`//`、`/*`、`*`、`"""`、`'''` 起始或位于 docstring 块内）；`[fenix-ignore:<item_id>]` 标记行 MUST 从该计数中扣除。
- `hygiene_item_id_annotation_lines`：新增或改写行中匹配 `code-review item [0-9a-f]{12}` 或 `item [0-9a-f]{12}` 的行数（允许值为 0，非 0 即违反）。
- `hygiene_oversize_items`：按提交 `items:` 清单把单提交产品代码改动行数摊到条目（单条目提交精确、多条目提交按条数均分上取整），超过 30 行且该条结果行 `reason` 为空的条目数。

三项指标 MUST 随批结果行写日志（任一非 0 时为 WARNING，否则 INFO），并累加进链 rollup（`chain_rollup.hygiene_*` 三键，缺批按 0）；`fix-progress` 读侧原样透出。扫描自身异常 MUST 被吞并留痕为「卫生核查未执行」，MUST NOT 影响合回与条目核销。

#### Scenario: 夹带编号注记被计为违反

- **WHEN** 某批分支一个提交在 `core/config.py` 新增 3 行 `# …（code-review item 5298b3ca315e）` 注记
- **THEN** 该批 `hygiene_item_id_annotation_lines` 为 3，批结果行以 WARNING 留痕
- **AND** 该批照常合回、条目照常核销

#### Scenario: 忽略标记不计注释

- **WHEN** 某批新增 2 行 `# [fenix-ignore:3c57cd9db3e8] …` 标记与 4 行其他注释
- **THEN** `hygiene_comment_lines_added` 为 4

#### Scenario: 超限条目无说明被计数

- **WHEN** 某单条目提交改动 44 行产品代码，且该条结果行无 `reason`
- **THEN** `hygiene_oversize_items` 为 1

#### Scenario: 链 rollup 累加

- **WHEN** 一条链三批的 `hygiene_comment_lines_added` 分别为 10、0、7
- **THEN** 收尾 `chain_rollup.hygiene_comment_lines_added` 为 17，`fix-progress` 读侧可见

#### Scenario: 扫描异常不影响主链

- **WHEN** 卫生扫描因 git 调用失败抛异常
- **THEN** 日志留痕「卫生核查未执行」，合回与核销按既有流程完成
