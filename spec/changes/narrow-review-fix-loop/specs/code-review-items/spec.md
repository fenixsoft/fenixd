## MODIFIED Requirements

### Requirement: 指纹去重

系统 SHALL 以 `fingerprint = sha1(file + category + 归一化 title)[:12]` 作为问题去重权威，避免周期性重复扫描产生重复条目；精确指纹未命中时，SHALL 再以「同文件邻域标题相似度」做第二级去重，把同一问题的措辞漂移合并到既有条目而非新增。

- 同一 fingerprint 再次被观测到时，MUST NOT 插入新条目，MUST 仅更新既有条目的 `last_seen_at`（并刷新 `severity`/`description` 等可变字段）。
- `title` 归一化规则 MUST 稳定可复现（如去首尾空白、折叠内部空白、大小写统一），保证同一问题跨轮 fingerprint 一致。
- 第二级去重：候选为同 `file` 且 `|line 差| ≤ 30` 的既有条目（每条发现最多比对 50 个最近邻候选）；归一化标题与候选的 `title` 或其 `alias_titles` 任一相似度（`difflib.SequenceMatcher.ratio`）≥ `WRITEOFF_TITLE_SIMILARITY_THRESHOLD`（0.55）即判为同一问题。
- 相似命中 MUST 走精确命中同款更新分支：刷新展示字段与 `last_seen_at` / `review_id` / `review_kind` / `reviewed_at`，MUST NOT 改写既有条目的 `fingerprint`、`item_id`、`first_seen_at`、`status`、`spec_name`；命中的新措辞 MUST 追加进 `alias_titles`（去重、上限 5，超出丢弃最早一条）。
- 相似命中的既有条目 `status` 为 `resolved` / `ignored` 时 MUST NOT 重开，MUST 把该条目 `recurrence_count` 加 1（缺省视 0）；`open` / `in_spec` 条目不计数。
- 返回值在 `inserted` / `updated` 之外 MUST 新增 `merged_similar`（相似命中的条数，是 `updated` 的子集）。
- 准入不准入的发现（见 review-ledger-admission）MUST 在两级去重之前被跳过，不参与相似合并、不写 `alias_titles`。

#### Scenario: 重复观测不新增条目

- **WHEN** 台账已含 fingerprint 为 `abc123` 的 open 条目，新一轮审查再次观测到同一问题
- **THEN** 台账条目总数 MUST NOT 增加，该条目 `last_seen_at` MUST 被更新为本次时间

#### Scenario: 跨轮指纹稳定

- **WHEN** 同一问题在两轮审查中标题仅首尾空白或大小写不同
- **THEN** 两轮 MUST 得到同一 fingerprint，MUST 判为同一条目

#### Scenario: 措辞漂移合并到既有条目

- **WHEN** 台账某文件 L120 处已有 open 条目标题「`loadItems` 的 useCallback 依赖遗漏 intl，切换语言后失败提示仍用旧语言」，新一轮在同文件 L118 报出「loadProjects 的 useCallback 依赖列表遗漏 intl，失败提示可能用旧语言渲染」（相似度 ≥ 0.55）
- **THEN** 台账条目总数 MUST NOT 增加
- **AND** 既有条目 `last_seen_at` 刷新，`alias_titles` 含新措辞，`fingerprint` / `item_id` / `status` 不变
- **AND** 返回值 `merged_similar` 为 1

#### Scenario: 已修复条目被换措辞重报不重开但计复发

- **WHEN** 某 `resolved` 条目所在位置被新一轮以相似度 ≥ 0.55 的不同措辞再次报出
- **THEN** 该条目 `status` 保持 `resolved`
- **AND** 其 `recurrence_count` 由缺省变为 1

#### Scenario: 远距离或低相似不合并

- **WHEN** 同文件一条发现与某既有条目标题相似度 0.9 但行距 80 行，或行距 5 行但相似度 0.40
- **THEN** 两种情形均按新条目插入，`merged_similar` 不计
