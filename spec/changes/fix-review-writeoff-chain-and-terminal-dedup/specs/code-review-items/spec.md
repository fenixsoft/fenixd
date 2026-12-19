## MODIFIED Requirements

### Requirement: 指纹去重

系统 SHALL 以 `fingerprint = sha1(file + category + 归一化 title)[:12]` 作为问题去重权威，避免周期性重复扫描产生重复条目；精确指纹未命中时，SHALL 再以「同文件邻域标题相似度」做第二级去重，把同一问题的措辞漂移合并到**仍 open** 的既有条目而非新增；相似命中**终态**条目时 MUST 新建条目并标记复发，MUST NOT 合并。

- 同一 fingerprint 再次被观测到时，MUST NOT 插入新条目，MUST 仅更新既有条目的 `last_seen_at`（并刷新 `severity`/`description` 等可变字段）；该既有条目为 `resolved` / `ignored` 时 MUST 同时 `recurrence_count += 1`（缺省视 0），状态不变。
- `title` 归一化规则 MUST 稳定可复现（如去首尾空白、折叠内部空白、大小写统一），保证同一问题跨轮 fingerprint 一致。
- 第二级去重：候选为同 `file` 且 `|line 差| ≤ 30` 的既有条目（每条发现最多比对 50 个最近邻候选）；归一化标题与候选的 `title` 或其 `alias_titles` 任一相似度（`difflib.SequenceMatcher.ratio`）≥ `WRITEOFF_TITLE_SIMILARITY_THRESHOLD`（0.55）即判为同一位置的问题。
- 相似命中 `open` / `in_spec` 条目：走精确命中同款更新分支，刷新展示字段与 `last_seen_at` / `review_id` / `review_kind` / `reviewed_at`，MUST NOT 改写既有条目的 `fingerprint`、`item_id`、`first_seen_at`、`status`、`spec_name`；命中的新措辞 MUST 追加进 `alias_titles`（去重、上限 5，超出丢弃最早一条）；计入 `merged_similar`。
- 相似命中 `resolved` / `ignored` 条目：MUST 按新发现插入新条目（`status=open`、自己的 `item_id` / `fingerprint` / `first_seen_at`），新条目 MUST 写 `recurrence_of: <既有条目 item_id>`；既有条目 MUST `recurrence_count += 1`，MUST NOT 改写其展示字段、MUST NOT 追加别名、MUST NOT 重开；计入 `recurrence_opened`（同时计入 `inserted`）。理由：同一位置在修复后以相似措辞再被报出，更可能是修复引入的新缺陷而非措辞漂移，合并会让它逃出修复池（实证 `26c26c2585ec`）。
- 返回值在 `inserted` / `updated` 之外 MUST 含 `merged_similar`（`updated` 的子集）与 `recurrence_opened`（`inserted` 的子集）。
- 准入不准入的发现（见 review-ledger-admission）MUST 在两级去重之前被跳过，不参与相似合并、不写 `alias_titles`。

#### Scenario: 重复观测不新增条目

- **WHEN** 台账已含 fingerprint 为 `abc123` 的 open 条目，新一轮审查再次观测到同一问题
- **THEN** 台账条目总数 MUST NOT 增加，该条目 `last_seen_at` MUST 被更新为本次时间

#### Scenario: 跨轮指纹稳定

- **WHEN** 同一问题在两轮审查中标题仅首尾空白或大小写不同
- **THEN** 两轮 MUST 得到同一 fingerprint，MUST 判为同一条目

#### Scenario: 措辞漂移合并到 open 条目

- **WHEN** 台账某文件 L120 处已有 open 条目标题「`loadItems` 的 useCallback 依赖遗漏 intl，切换语言后失败提示仍用旧语言」，新一轮在同文件 L118 报出「loadProjects 的 useCallback 依赖列表遗漏 intl，失败提示可能用旧语言渲染」（相似度 ≥ 0.55）
- **THEN** 台账条目总数 MUST NOT 增加
- **AND** 既有条目 `last_seen_at` 刷新，`alias_titles` 含新措辞，`fingerprint` / `item_id` / `status` 不变
- **AND** 返回值 `merged_similar` 为 1

#### Scenario: 已修复位置以相似措辞再报出视为复发新建条目

- **WHEN** 某 `resolved` 条目所在位置被新一轮以相似度 ≥ 0.55 的不同措辞再次报出
- **THEN** 台账 MUST 新增一条 `open` 条目，其 `recurrence_of` 为既有条目 `item_id`
- **AND** 既有条目 `status` 保持 `resolved`，`recurrence_count` 由缺省变为 1，`alias_titles` 不变
- **AND** 返回值 `inserted` 与 `recurrence_opened` 均计 1

#### Scenario: 精确重观测已修复条目只计复发

- **WHEN** 新一轮观测到与某 `resolved` 条目 fingerprint 完全相同的发现
- **THEN** 不新增条目、不重开，该条目 `recurrence_count` 加 1，`last_seen_at` 刷新

#### Scenario: 远距离或低相似不合并

- **WHEN** 同文件一条发现与某既有条目标题相似度 0.9 但行距 80 行，或行距 5 行但相似度 0.40
- **THEN** 两种情形均按新条目插入（无 `recurrence_of`），`merged_similar` / `recurrence_opened` 不计

### Requirement: 全仓快照核销

全仓快照 SHALL 作为权威快照用于自动核销已消失的问题；核销的**覆盖资格**与**观测集** MUST 采用同一跨重派链口径，且本链自己入账的条目 MUST NOT 被本链核销。

- 核销资格：`manual_full` 审查完成后，或 `scheduled` 且全仓收集（`window_start=None`，即 scope=`full` 档）的 run 成功收尾后；`manual_window` 与窗口档 `scheduled` MUST 只增不核销；error 收场 MUST NOT 核销。
- 覆盖完整性门：核销仅在累计覆盖 ⊇ 完整 manifest 时执行——携带 `redispatch_of` 的续审 / 重派 run 以链根 run 的完整 manifest 为基准、跨重派链累计判定（`cumulative_covered_files`）；普通全仓 run 以本轮 manifest 对本轮产物累计判定；覆盖不完整时写 pending-writeoff 锚、降格 partial 并武装续审，MUST NOT 核销。
- 观测集跨链累计：携带 `redispatch_of` 的 run 在核销前，观测记录集 MUST = 本 run 产物行中的发现 ∪ 链上其余 run（链根与同链全部重派 run）的产物行发现；`redispatch_chain_run_ids` 自入参 run 向**后代**展开，链展开 MUST 以链根（本 run `redispatch_of` 指向的原 run）为入参（与覆盖门 `cumulative_covered_files` 同一链集与入参），祖先集 = 链上除本 run 外全部 run——以续审 run 自身 id 入参在扁平链（`redispatch_of` 恒指向链根）下只返回本 run、取不到祖先；产物行发现经 `read_review_out_rows` 读取，缺失 / 损坏产物按空集并留痕；观测记录去重口径不变（同指纹 1:1 领用）。
- 链内新入账保护带：`resolve_snapshot` 接受可选 `protect_first_seen_after`（ISO 时刻）；`first_seen_at` 晚于该时刻的 open 条目 MUST NOT 被核销（按已观测处理，状态与字段不变）。续审 / 重派 run 的调用方 MUST 传链根 run manifest 的 `requested_at`；普通全仓 run 不传（无保护带）。保护带 MUST NOT 影响 `in_spec` / `ignored` 条目（本就不核销）与相似对账迁移分支。
- 台账中仍为 `open` 但本轮（按上述观测集）未再被观测到、且不在保护带内的条目 MUST 置为 `resolved`（`resolution=snapshot_closed`，记录核销时间）；已 `in_spec` 或 `ignored` 的条目 MUST NOT 被自动核销覆盖。
- 核销执行后 MUST 清除 pending-writeoff 锚；观测集为空 MUST 拒绝核销（拒绝空集核销）。

#### Scenario: 全仓审查核销已修复问题

- **WHEN** 台账含一条 open 条目（上轮全仓审查发现），本次全仓审查未再观测到它
- **THEN** 该条目 MUST 置为 `resolved`，MUST NOT 继续显示在默认 open 列表

#### Scenario: 窗口审查不核销

- **WHEN** 一次 `manual_window` 审查未观测到某条窗口外的 open 问题
- **THEN** 该条目 MUST 保持 `open`，MUST NOT 被置为 `resolved`

#### Scenario: 续审不核销链内新入账条目

- **WHEN** 主 run 入账 28 条 open（含 6 条 major）后 19 分钟，锚续审 run 完成 36 个剩余文件并满足累计覆盖
- **THEN** 核销观测集 MUST 含主 run 的 28 条发现（跨链累计），28 条全部保持 `open`
- **AND** 即使主 run 产物行缺失，保护带仍使 28 条保持 `open`（其 `first_seen_at` 晚于链根 `requested_at`）

#### Scenario: 续审仍核销链前已消失的问题

- **WHEN** 台账含一条 3 天前入账、未被修复链处理、本次主 run 与续审 run 均未再观测到的 open 条目
- **THEN** 该条目 MUST 置为 `resolved`（`snapshot_closed`）

#### Scenario: 普通全仓 run 无保护带

- **WHEN** 一次无 `redispatch_of` 的 scheduled 全仓 run 覆盖完整且未再观测到某条昨夜入账、尚未修复的 open 条目
- **THEN** 该条目按既有口径置为 `resolved`（与改动前一致，保护带只作用于续审 / 重派链）
