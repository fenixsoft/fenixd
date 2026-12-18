## ADDED Requirements

### Requirement: 发现准入与已报标题对照

`agents/code-review.md` SHALL 含「发现准入」段，把审查器的上报口径收窄到与台账准入门同一规则：只上报 `critical` / `major`，或 `minor` 且 `category` 为 `correctness` / `security`；`info` 档废除；导致错误行为的健壮性 / 一致性问题按 `correctness` 上报；风格、命名、注释与 docstring 准确性、与包内惯例或口径的一致性、防御性检查是否冗余、同值常量是否收敛、结构是否便于维护即使成立也 MUST NOT 落盘。该段 MUST 声明覆盖上文「审查维度」「严重度」的报告口径，输出契约、落盘纪律、429 处置、忽略标记等其余条款不变。入账门（review-ledger-admission）仍是硬保证；提示词收窄不替代入账门。

框架在派发时 SHALL 从台账生成已报标题对照文件 `.fenix/code-review/recent-titles-<run_id>.json`：按 `file` 分组，取 `last_seen_at` 在近 30 天内、任意 `status` 的条目标题（含 `alias_titles`），每文件最多 20 条（按 `last_seen_at` 倒序），原子写入；提示词 MUST 引用该路径并要求：上报某文件前先查该文件的已报标题，指向同一问题的（换措辞亦算）不报；派发子代理时 MUST 把该批文件对应的已报标题内联进子代理 prompt。run 收尾 MUST 删除该文件（清理失败只留痕）。

#### Scenario: 审查器按准入规则上报

- **WHEN** 审查器在某文件发现一条「同值常量未收敛」的 consistency 问题和一条「并发下 `conn.send` 无锁保护」的 correctness 问题
- **THEN** 只有 correctness 问题落盘（severity 按 consequence 标 critical/major/minor）
- **AND** consistency 问题不出现在产物行中

#### Scenario: 对照文件生成与注入

- **WHEN** 派发一轮 `code-review-<ts>` 且台账中 `core/config.py` 近 30 天有 37 条已报标题
- **THEN** `.fenix/code-review/recent-titles-code-review-<ts>.json` 存在，`core/config.py` 键下恰有 20 条标题
- **AND** 派发 prompt 含该路径与「换措辞重报视为未上报」条款

#### Scenario: 收尾清理

- **WHEN** 该 run 以 success 或 error 任一终态收尾
- **THEN** 对照文件被删除；删除失败只留 WARNING，不改终态

#### Scenario: 子代理派发内联已报标题

- **WHEN** 编排者把 `b3` 批（含 `core/config.py`）派给子代理
- **THEN** 子代理 prompt 内含 `core/config.py` 的已报标题清单
