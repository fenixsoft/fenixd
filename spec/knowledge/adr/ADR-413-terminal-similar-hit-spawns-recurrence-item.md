# ADR-413：台账相似去重命中终态条目一律新建复发条目，不合并不重开

date: 2026-12-19
status: accepted

## Context

审查台账二级去重（同文件 ±30 行邻域标题相似度 ≥0.55）曾把相似命中终态（`resolved`/`ignored`）条目的新发现合并为别名、只递增 `recurrence_count`。该规则假设终态命中是措辞漂移，但实证 `26c26c2585ec` 给出另一形态：修复本身在同一位置引入新缺陷，再报出的标题与前驱相似——合并让新缺陷逃出修复池，持续留在主树。两个备选均被否决：「相似度 ≥0.8 才允许合并终态」实测无法同时放过真漂移与拦住回归（实证对相似度约 0.7–0.8）；「重开旧条目（status 回 open）」会让旧 `item_id`/`first_seen_at` 承载的龄期与归属被改写，与失败档案、链内跳过集的判重口径冲突。

## Decision

相似命中 `resolved`/`ignored` 终态条目时 MUST NOT 合并、MUST NOT 重开：按新发现插入全新 `open` 条目（自己的 `item_id`/`fingerprint`/`first_seen_at`/展示字段），新条目写 `recurrence_of: <既有条目 item_id>`；既有条目只 `recurrence_count += 1`，展示字段与别名表不动。命中 `open`/`in_spec` 条目仍按措辞漂移合并刷新。`recurrence_of` 作为条目可选字段随行透传，不建独立关系表（反向查询由 `recurrence_count` 与扫描满足，独立表需要迁移与联表）。返回值以 `merged_similar`（`updated` 子集）与 `recurrence_opened`（`inserted` 子集）分列两支。

## Consequences

- 修复引入的回归按全新条目进入修复池与失败档案；复发关系可按 `recurrence_of`/`recurrence_count` 两向聚合。
- 真正的措辞漂移重报（终态命中）会多出一条待修条目，由审查器侧已报标题对照与修复器 `false_positive` 出口（带 `fenix-ignore` 标记）兜底——宁可多修一条，不可漏掉回归。
- 消费方不得按「同位置相似条目存在」折叠新条目；`recurrence_of` 只作溯源链接，不参与指纹。
- 后续若漂移误报占比过高，方向是对终态命中加「描述相似度」二次判别，而不是回到合并语义。
