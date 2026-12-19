# 代码审查问题台账（items.jsonl）

<!-- knowledge: capability=code-review-items rev=8
     sources=spec/archive/2026-09-24-add-code-review-agent-and-quality-tab,spec/archive/2026-10-06-evo-add-code-review-ratelimit-resume,spec/archive/2026-10-30-evo-add-review-night-defer-snapshot-writeoff,spec/knowledge/_inbox/done/memory-distill-unspec-landed-rules.md,spec/archive/2026-12-05-evo-drain-inflight-run-protection,spec/changes/narrow-review-fix-loop,spec/changes/fix-review-writeoff-chain-and-terminal-dedup -->

代码审查发现跨轮持久化的唯一台账：以 JSONL 逐条记录问题、按指纹去重、按全仓快照核销，向修复 SPEC 生成与 code-fix 车道供料。

## 规则

- 台账路径 `.fenix/code-review/items.jsonl`，每行一条 JSON。
- 每条至少含字段：`item_id`、`project`、`review_id`、`review_kind`、`reviewed_at`、`spec`、`file`、`line`、`severity`、`category`、`title`、`description`、`suggestion`、`evidence`、`fingerprint`、`status`、`spec_name`、`first_seen_at`、`last_seen_at`；相似合并产物另带 `alias_titles`（历史措辞别名表，上限 5）与 `recurrence_count`（终态条目复发计数）；复发新建条目另带 `recurrence_of`（指向被命中终态条目的 `item_id`，仅终态相似命中时写入，读侧随行透传、缺省不补）。
- `review_kind` 取值 `scheduled`（周期自省）/ `manual_full`（手动全仓）/ `manual_window`（手动本周期）。
- `severity` 取值 `critical | major | minor | info`；写读双归一：写侧 `normalize_severity()`（`core/code_review.py`，口径同 artifacts.py severity_map：high/medium→major、low→minor、空→info、四档之外未知值透传 fail-open）接入 `upsert_findings`，读侧 `read_code_review_items` 返回前就地归一——存量漂移行零迁移治愈，随下次 upsert 自然刷新盘上值。
- severity 不参与 `fingerprint`（归一不影响去重）；出现四档之外未知值在 `_SEVERITY_NORMALIZE` 表补值，MUST NOT 改消费端逐处适配。
- `status` 取值 `open | in_spec | resolved | ignored`。
- `item_id` 唯一且稳定（同一问题重复观测不变）。
- 指纹去重权威 + 邻域相似合并两级去重：一级权威 `fingerprint = sha1(file + category + 归一化 title)[:12]`；`title` 归一化规则稳定可复现（去首尾空白、折叠内部空白、大小写统一），保证同一问题跨轮指纹一致、判为同一条目。同一 fingerprint 再次被观测到时不插入新条目，仅更新既有条目的 `last_seen_at`（并刷新 `severity`/`description` 等可变字段）；既有条目为 `resolved` / `ignored` 终态时同时 `recurrence_count` 加 1（缺省视 0，状态不变不重开，fix-review-writeoff-chain-and-terminal-dedup）。
- 二级相似去重（narrow-review-fix-loop）：精确指纹未命中时，与同 `file` 且 `|line 差| ≤ 30` 的既有条目（每条发现最多比对 50 个按行距升序的最近邻候选）做归一化标题相似度比对（`difflib.SequenceMatcher.ratio` ≥ `WRITEOFF_TITLE_SIMILARITY_THRESHOLD` 0.55，与候选 `title` 或其 `alias_titles` 任一比对），命中按既有条目 `status` 分流（open/in_spec 合并刷新、终态新建复发条目，见下）；未命中（行距超限或相似度不足）按普通新发现插入条目，不写 `recurrence_of`、不计 `merged_similar` / `recurrence_opened`：
  - 相似命中走精确命中同款更新分支：刷新展示字段（line/severity/description/suggestion/evidence）与 `last_seen_at` / `review_id` / `review_kind` / `reviewed_at`；MUST NOT 改写既有条目的 `fingerprint`、`item_id`、`first_seen_at`、`status`、`spec_name`，`title` / `category` / `file` 同样保持存量（三者是指纹构成与分组键，刷新会使条目存量指纹与复算值脱钩并丢「旧措辞锚」，链式漂移比对失效）；
  - 命中的新措辞追加进 `alias_titles`（按归一化标题去重、上限 5、超出丢最早一条）；别名表与标题共同构成后续比对的措辞集，防「A→B 合并、C 更像 A 不像 B」的链式漂移漏合；
  - 相似命中既有条目按 `status` 分流（fix-review-writeoff-chain-and-terminal-dedup）：命中 `open` / `in_spec` 条目按上述合并分支刷新（不计数）；命中 `resolved` / `ignored` **终态**条目时 MUST NOT 合并，MUST 按新发现插入全新 open 条目（自己的 `item_id` / `fingerprint` / `first_seen_at` / 展示字段）并写 `recurrence_of: <既有 item_id>`，既有条目只 `recurrence_count` 加 1（缺省视 0）、不改展示字段、不追加别名、不重开——同一位置修复后以相似措辞再报出更可能是修复引入的新缺陷而非措辞漂移，合并会让它逃出修复池（实证 `26c26c2585ec`）；候选筛选同位置并存 open 与终态候选时优先取 open 合并；
  - 返回值含 `merged_similar`（相似合并条数，`updated` 的子集）与 `recurrence_opened`（终态命中新建条目数，`inserted` 的子集）；
  - 准入不准入的发现（见 [review-ledger-admission](review-ledger-admission.md)）在两级去重之前被跳过，不参与相似合并、不写 `alias_titles`；
  - `line` 无效（0/None）的既有条目不参与相似比对；缺 `line` 的发现经 `_coerce_line` 容错归一后参与。
- `resolve_snapshot` 的观测认领（`_claim_observations`）沿用精确指纹口径不变，不引入相似认领（快照核销宁锁勿白洗；其存量对账迁移逻辑独立于本二级去重，见下文核销条款）。
- 全仓快照核销资格：`manual_full` 审查完成后，或 `scheduled` 且全仓收集（`window_start=None`，即 scope=`full` 档周期审查）的 run 成功收尾后，台账中仍 `open` 但本轮（按下方观测集口径）未再被观测到的条目置为 `resolved`（记录核销时间），不再出现在默认 open 列表；`manual_window` 与窗口档 `scheduled`（`window_start` 非 None）只增不核销（窗口审查只见窗口内文件，部分覆盖下核销必白洗）；一切 error 收场绝不核销（抢救路径只 upsert 落账，`resolve_snapshot` 不可达）；`in_spec` / `ignored` 条目不被自动核销覆盖。
- 核销观测集跨链累计（fix-review-writeoff-chain-and-terminal-dedup，与覆盖门同口径）：携带 `redispatch_of` 的续审/重派 run 在核销前，观测记录集 MUST = 本 run 产物行发现 ∪ 链上其余 run（以链根为入参展开 `redispatch_chain_run_ids`——`redispatch_of` 恒指向链根，与覆盖门 `cumulative_covered_files` 同一链集与入参；祖先集 = 链上除本 run 外全部 run）的产物行发现（经 `read_review_out_rows` 取行内 `findings`，缺失/损坏按空集并 WARNING 留痕），与覆盖完整性门的链累计口径对齐；`redispatch_of` 为空的普通全仓 run 观测集行为不变。锚驱动续审只审剩余文件，观测集若只含本 run 发现会把主 run 刚入账、尚未进修复链的条目当成「本轮未再观测」整体核销（12-19 事故 28 条 `snapshot_closed`，本条与保护带双保险封堵）。
- 链内新入账保护带（同上 SPEC）：`resolve_snapshot` 接受可选 `protect_first_seen_after`（ISO 时刻，经 `_parse_gate_ts` 同款解析；不可解析按无保护带并 warn-once）——`first_seen_at` 晚于该时刻的 open 条目按已观测处理（状态与全部字段不变、不计 `snapshot_closed`、不参与相似对账领用竞争），续审/重派 run 的调用方传链根 run manifest 的 `requested_at`（manifest 缺失/无该字段时不传并留痕）；普通全仓 run 不传（无保护带）。条目 `first_seen_at` 缺失/不可解析按受保护处理并留痕（宁锁勿白洗）；保护带不影响 `in_spec` / `ignored` 条目与相似对账迁移分支。返回值含 `protected`（受保护条数）。
- 快照核销覆盖完整性门（解锁唯一判定点在 run 收尾段，调度消费侧不重复判定）：核销仅在本轮累计覆盖 ⊇ 完整 manifest 时执行——重派 run（携带 `redispatch_of`）以原 run 完整 manifest 为基准、跨重派链累计判定，普通全仓 run（manual_full 或全仓 scheduled）以本轮 manifest 对本轮产物累计判定；manifest 缺失/损坏/为空或守卫异常一律按未覆盖锁定，锁定时维持抢救红线不核销、等剩余文件补齐后由后续 run 解锁（宁锁勿白洗，见 [repo-review-ratelimit-resume](repo-review-ratelimit-resume.md)）。agent 静默少审（自行切批只审 manifest 子集致覆盖不全）同样被锁定。核销另设 observed 非空门：本轮无可归一指纹（findings 缺 file/title）时拒绝核销，防空集核销误置全部 open 为 resolved。
- pending-writeoff 待核销锚：error 收场抢救落账 `inserted` 或 `updated` > 0，或全仓 run 重启旗标响应单批收尾退出（success 收场亦可，机制详见 [计划内排水窗与在飞 run 保护](../daemon-runtime/daemon-lifecycle.md)）时写锚文件 `.fenix/code-review/writeoff-pending.json`（含 `run_id`、`inserted`/`updated`、时刻；flock 原子写），覆盖写——新事故顶旧锚，只留最近一次待核销现场。锚只承载「有部分覆盖待核销」的观测事实，不参与核销解锁判定（解锁唯一由覆盖完整性守卫把关）；写锚失败只留痕，不改变抢救既有语义。
- 锚清除点：任一 run 收尾执行了全仓快照核销，或覆盖完整成功收尾（核销解锁分支走完）时清除；部分覆盖锁定分支保持锚在位，等剩余文件补齐后由后续收尾清除。清锚失败只留痕，不改变收尾终态。
- 锚存在期间，审查完成日志两处落账文案追加「部分覆盖待核销（run_id=…）」标注：观测走日志，不加告警、不进 dashboard 新页；标注读取异常按无锚处理，不影响完成日志主路径。
- 锚驱动剃余续审：锚存在时即派发续审——消费主通道为独立周期扫描（挂 AdminMonitor 巡检 tick，`admin.interval_minutes` 缺省 5 分钟），不等每日周期函数节拍，被杀当日覆盖空窗压缩到分钟级；每日周期检查点锚分支保留，单飞闸互斥不重派。扫描绕过 last_run_date 同日防重闸与 run_at 时点门（同日闸语义是「当日已完成一轮」，锚在场恰证明当日未完成；派发前照写同日防重，续审轮即当日一轮）；夜窗顺延与单飞闸保留（预计在飞区间命中夜间静默窗本轮不派，窗末后巡检自然触发）。剃余按「全量清单 − 抢救已落账覆盖文件」的剩余清单派发（复用 429 限流重派既有 `redispatch_of` 形参传锚 run id，收尾守卫按原 run 及其链产物累计覆盖判解锁——MUST NOT 整轮全量重烧，MUST NOT 另起新形参绕过守卫落普通分支）；剩余清单为空则本轮跳过派发（照写同日防重、锚保持原样，核销解锁仍由收尾守卫判定）；剃余失败回退全量清单派发但仍标注 `redispatch_of`（守卫按原 manifest 判覆盖）。结构化留痕与续审 run 档案注记 reason 恒为 `writeoff_resume`（含剩余文件数与来源 run id；注记与续审检索对账键一致，不复用 429 ratelimit 字面）。
- `ignored` 置入出口两处：用户在 Dashboard 显式标记；code-fix agent 拒绝出口（产物行 `skip_reason` ∈ false_positive/not_worth_fixing）经 `mark_ignored` 降级——仅 `open` 可降（`in_spec`/`resolved` 不触碰），记 `ignored_by`/`ignored_reason`/`ignored_at` 供人工重开。标记后不出现在默认问题列表。
- `in_spec` 在条目被用于生成修复 SPEC 时自动置入，并记录 `spec_name`；`resolved` 由全仓快照核销置入。
- 状态流转幂等：重复标记为同一状态不报错、不产生副作用。

## 代码锚点

- 主实现：`core/code_review.py`（`upsert_findings` 两级去重与终态复发新建、`resolve_snapshot` 核销/保护带/相似对账迁移、`normalize_severity` 写侧归一、`read_review_out_rows` 产物行读取、pending-writeoff 锚读写清三件套）
- 调用方与观测集构造：`core/agent_runner/maintenance_runs.py`（收尾观测集现算与跨链累计、链根保护时刻推导、锚续审派发）
- 读侧消费：`core/dashboard/data/code_review.py`（`recurrence_of` 随行透传）、`core/dashboard/static/src/pages/projects/components/QualityTab.tsx`（「复发自」标签渲染）
- 守卫测试：`tests/test_code_review_writeoff_chain.py`（保护带/跨链累计/产物损坏/链前核销/普通 run 无保护带）、`tests/test_code_review_dedup_similarity.py`（两级去重与终态新建）、`tests/test_code_review.py`（台账字段与状态流转契约）

## 溯源

- 2026-09-24 add-code-review-agent-and-quality-tab（spec/archive/2026-09-24-add-code-review-agent-and-quality-tab） — 新建问题台账：字段契约与三组枚举、指纹去重权威、manual_full 快照核销语义（scheduled/manual_window 只增不核销）、ignored/in_spec/resolved 流转与幂等。
- 2026-10-06 add-code-review-ratelimit-resume（spec/archive/2026-10-06-evo-add-code-review-ratelimit-resume） — 全仓快照核销加装覆盖完整性门：累计覆盖不完整（含重派链口径）不核销，宁锁勿白洗。
- 2026-10-30 evo-add-review-night-defer-snapshot-writeoff（spec/archive/2026-10-30-evo-add-review-night-defer-snapshot-writeoff） — 核销资格从「仅 manual_full」放宽为「manual_full 或全仓收集的 scheduled（window_start=None）」（窗口档与一切 error 收场绝不核销红线不变）；error 收场抢救落账写 pending-writeoff 待核销锚（覆盖写、核销执行或覆盖完整收尾清锚）；审查完成日志追加部分覆盖待核销标注（观测走日志）。
- 2026-10-30 evo-review-night-window-resume-hardening — 待核销锚驱动剃余续审（剩余清单派发、空剩余跳过派发、剃余失败回退全量但仍标注 redispatch_of）；调度侧跨窗顺延时长估计均值改 max（详见 [code-review-agent](code-review-agent.md)）。
- 2026-11-04 memory-distill-unspec-landed-rules（spec/knowledge/_inbox/done/memory-distill-unspec-landed-rules.md） — severity 写读双归一（写侧 normalize_severity 接入 upsert_findings、读侧返回前就地归一治愈存量漂移、不参与指纹）；ignored 增 code-fix 拒绝出口（mark_ignored 仅 open 可降、记 ignored_by/reason/at）。
- 2026-11-17 evo-drain-inflight-run-protection（spec/archive/2026-12-05-evo-drain-inflight-run-protection） — 锚消费提为 AdminMonitor 巡检 tick 独立周期扫描即时续审（绕同日防重闸与 run_at 时点门、留夜窗/单飞闸，覆盖空窗从次日节拍压缩到分钟级）；重启旗标响应退出路径成为锚的第二写入口（success 收场亦落锚）；续审 run 档案注记 reason 由硬编码 429 ratelimit 改 writeoff_resume 与对账键一致
- 2026-12-18 narrow-review-fix-loop（spec/changes/narrow-review-fix-loop） — 指纹去重扩为两级（精确指纹 + 同文件 ±30 行邻域标题相似度 0.55）：相似命中按同条目刷新（fingerprint/item_id/first_seen_at/status/spec_name/title/category 不动）、新措辞入 `alias_titles`（去重上限 5）、终态命中计 `recurrence_count` 不重开、返回值增 `merged_similar`；准入丢弃的发现先于两级去重被跳过（口径见 [review-ledger-admission](review-ledger-admission.md)）；字段清单增 `alias_titles` / `recurrence_count`；resolve_snapshot 观测认领口径不变（不引入相似认领）
- 2026-12-19 fix-review-writeoff-chain-and-terminal-dedup（spec/changes/fix-review-writeoff-chain-and-terminal-dedup） — 核销观测集与覆盖门同链累计口径（续审/重派 run 观测集 = 本 run 发现 ∪ 链上其余 run 产物行发现）；`resolve_snapshot` 增链内新入账保护带（`protect_first_seen_after` 锚定链根 requested_at、`protected` 计数，双保险 design D1/D2）；指纹去重终态相似命中从「合并为别名计 recurrence_count」改为「新建 open 条目写 `recurrence_of` + 旧条目 `recurrence_count` 加 1」（精确指纹命中终态仍只计复发不重开；返回值增 `recurrence_opened`）；字段清单增 `recurrence_of`。动因：12-19 首夜主 run 28 条（6 major）被续审误核销（观测集与覆盖门口径不一致）；`26c26c2585ec` 修复引入的新缺陷被终态相似合并吞掉逃出修复池
