# 告警生命周期自动闭环

<!-- knowledge: capability=alert-lifecycle rev=6
     sources=spec/archive/2026-09-06-add-alert-auto-resolve,spec/archive/2026-10-25-add-alert-self-heal-marking,spec/archive/2026-10-27-evo-add-signal-subject-terminal-close,spec/archive/2026-11-16-add-inconclusive-alert-verified-close,spec/archive/2026-11-16-add-provider-validation-alert-governance,spec/changes/evo-escalation-terminal-supersede-coverage -->

告警条目与底层 spec 状态的状态联动收口机制：spec 附着族（升级条目与信号条目皆然）按条件解除自动消解，基础设施瞬态族按签名安静自愈标注；告警携带根因标签（cause），同根因修复观测点通过时未处理告警批量失效（superseded 旁路）；自动收口只作用于人工甄别面的告警条目，不触碰 disposition 台账。

## 规则

**总则（两类收口共用）**

- 告警条目写入时附带结构化 `trigger` 字段（经 `alert_lifecycle.attach_trigger` 统一埋点）：包含可判定闭环的类型标识与关联对象，闭环判定不解析自然语言 description。signal_type → condition 映射表之外的类型不写 trigger、永不自动闭环（保守缺省）。
- 自动闭环不覆盖人工处理记录：`handled=True` 的条目一律跳过，字段与时间戳逐位不变。
- 闭环判定证据只取告警条目自身时间戳（`last_seen` 缺失回落 `created`），判定输入（告警列表、当前时刻、spec 状态表）全部由调用方注入；`alert_lifecycle` 模块保持纯函数，不读写文件、不读日志、不依赖锁。
- 自动收口只作用于人工甄别面的告警条目本身，MUST NOT 改写 disposition 记录本体（result/status 逐位不变）——处置台账不被旁路改写是 AdminMonitor 生效核查 fail-closed 契约的前提。

**根因标签（cause）与 superseded 批量失效旁路**

- 告警入账携带根因标签 `cause`（封闭枚举：model-chain / harness-cli / init-stray / contract / daemon-error / unknown），由信号产生方按 signal_type→cause 封闭映射标注，与 signal_type/severity 正交——同 signal_type 可因归因不同携带不同根因（如派发失败可归因模型链或 CLI）。读侧对 cause 缺席/非法容错为 unknown，不臆造枚举值；信号合并不改写已落盘 cause。面板可按根因过滤/分组。
- 存量账本回填：daemon 启动首轮对无 cause 的未处理告警按封闭映射推断回填（映射随枚举单测固化），resolve_note 注「存量回填：」前缀；映射外保持 unknown、不参与 supersede；已 handled 记录不动（人工处置历史不旁路改写）。
- 同根因修复生效触发该根因全部未处理告警批量 superseded：触发判据是「根因对应的修复观测点通过」，每根因一个可判定判据，触发须实测证据齐备——model-chain 观测点为双半判据（provider 引用校验干净加载 **且** 其后派发成功，两半不全不触发）；harness-cli 观测点对接 harness 启动自检态（未落地前该根因留人工处置）；init-stray/contract 等其余根因不自动失效，枚举与观测点可扩展（新根因须随附可判定观测点）。
- 写回形态：单事务原子批量（一把排他锁内读改写全量）置 `handled=True`、`handled_by="superseded"`、`handled_at` 失效时刻、`resolve_note` 记触发观测点注记；零命中零写回（mtime 不变）。作用面限 kind ∈ {signal, escalation}、cause 显式相等且未 handled 的记录；cause=unknown 硬拒参与自动失效（归因不明参与批量失效会把误归因放大成批量误失效）。未处理计数与升级链引用随 handled 自然扣除。
- 既有终态语义不变：superseded 为独立终态旁路，与 auto-resolve / auto-self-heal / 人工 confirmed-close 路径并存，不拦截任一既有路径。
- 面板呈现与纠错面：superseded 条目折叠「已失效」分组（默认收起、可展开，与已解决区可辨），不与待处理项混排；人工撤销入口仅对 `handled_by=superseded` 的记录生效（其余终态路径不可经此回退），恢复未处理态并注记撤销——误失效的人工纠错面。

**spec 附着族：条件解除自动消解（auto-resolve）**

- 条件注册表 `_SIGNAL_CONDITIONS`（signal_type → condition 单源映射，登记即经 `attach_trigger` 自动埋点）：verify_fail_escalation / blocked_stuck / spec_content_missing 挂 `spec_terminal_or_unblocked`（关联 spec 到达终态或离开 blocked 即解除）；spec_delivered_no_content / instant_fail_storm / env_fix_receipt_unverified 挂 `spec_delivered_adjudicated`，仅当关联 spec 到达终态（done/pushed/archived）才自动闭环（信号产生时 SPEC 停在待裁决/秒挂冷却/回执待落地等在途状态，宽松解除条件会被下一轮立即消解、使人工无从看见）；daemon_errors / run_infra_failure / self-evolution 登记 `infra_transient_self_healed`（仅供埋点，判定由自愈分支承接）；inconclusive_loop 挂 `spec_verified`。映射之外的类型不写 trigger、永不自动闭环（保守缺省）。
- 处置回执落地校验升级（env_fix_receipt_unverified，env 阻塞族处置闭环「声称已修复并复位重验」回执的未落地形态）挂 terminal-only 族收口：诉求 SPEC 到达终态即「诉求已完成、告警前提消失」，终态是强于回执预期迁移的落地证据（done 以全量重验翻绿的洗白门禁为前提；`spec_terminal_or_unblocked` 宽松族对非 blocked 在途 SPEC 一律判解除、会把在途告警提前收口，不可挂）——收口依据是诉求真实完成，不放宽回执预期。写回 handled_by=auto-resolve、注记含终态与状态变更时刻；新告警经创建点既有 attach_trigger 自动携带对账锚点，存量无 trigger 条目经启动回填按同条件收口。
- 收敛核查升级族不注册自动收口：孤儿处置生效核查升级（verify_regression_missing）主体无 spec（spec=None），不进条件注册表、永不自动闭环——出口保持人工三选一裁决，自动收口会架空孤儿处置生效核查的 fail-closed 防线。
- 收口通道按 kind×条件族双重界定：kind=escalation 一律走本判定；kind=signal 仅当属 spec 附着条件族（trigger 条件已识别，或存量回填口径下 signal_type ∈ {verify_fail_escalation, blocked_stuck, inconclusive_loop, env_fix_receipt_unverified}）才进入。签名安静自愈族与未登记族的 signal 条目不进本通道，仍归自愈判定或人工闭环——收口面按条件族白名单而非全部 kind=signal，防「主体终态但仍需人工关注的信号」被误收口。族判定为单源谓词，判定端 kind 门与盘点通道 pending 过滤共用。
- 闭环判定以关联 spec 为锚：主体 spec 仍处 blocked 时信号保持原状，升级与派发行为不变；处置组形态的升级滞留（主体非 spec）不在自动解除覆盖面，须人工闭环。
- 收口注记附主体终态/解除时刻（取 specs 状态表 entry 的 `updated` 字段，即最后状态变更时刻，非精确终态时间戳；字段缺失时保持既有表述、不硬造时刻）。spec 未达终态而解除（如已回 ready/implementing）时注记用中性表述（「当前状态 X，已非 blocked（视为解除）」），不断言该 spec 的历史 blocked 路径。
- 验证翻绿条件 `spec_verified`（inconclusive_loop，env 豁免握手停车族）：关联 spec 状态到达 `verified`（或其后终态 `done`/`pushed`）即自动收口。收口=「豁免裁决问题的前提已消失」，证据是验证引擎的 verified 判定（洗白门禁背书），不信任任何 agent 处置自述、不替代人工裁决——环境修不好就永不 verified、告警永不收口，fail-closed 由结构自带。双 kind 同治：escalation 与 kind=signal 条目同走本条件。
- `spec_verified` 只认「真翻绿」：testing/blocked/implemented 等在途态、状态缺失或 spec 不在状态表一律不收口——离开停车态不构成解除证据（spec 离开 blocked 回 testing 但环境仍坏时收口即假闭环）。翻绿收口注记：`spec <名> 验证已翻绿（状态 <状态>）——env 豁免裁决问题前提消失（验证翻绿收口）`，附状态表 `updated` 时刻（缺失不硬造），存量回填形态加「存量回填：」前缀；本条件族无 close_cause（条件族通道审计口径）。
- verified 落定后 spec 被打回重验（VERIFIED→TESTING 回退）不重开已收口条目——打回后再现 env 停车由新一轮信号产生新告警，审计链完整。
- 写回形态：`handled=True`、`handled_at` 为解除时刻、`handled_by="auto-resolve"`、`resolve_note` 由判定端生成并经写回端透传（写回端不另造内容），信号本体字段（description/escalated 等）原样保留。写回 kind 门为 escalation+signal，其余 kind（disposition 等）不经本路径写回。有 spec 字段且命中条件枚举的条目只走本判定，不与自愈判定双重判定。

**基础设施瞬态族：签名安静自愈（auto-self-heal）**

- 覆盖族注册表 `SELF_HEAL_SIGNAL_TYPES`：daemon_errors（日志指纹风暴）、run_infra_failure（链路 infra 熔断）、self-evolution（evo 分析 run 失败）；注册表外 signal_type 永不自愈闭环。
- 安静判定：最近复现时刻距当前 ≥ `admin.self_heal_quiet_minutes`（默认 1440 分钟，可配；非正整数/类型错误回退默认）即视为已自愈——窗口须盖过一次完整复发周期，避免收口后立即重开。
- 收敛升级条目（`kind=escalation`、spec 为空、带 `admin_run_id`）的最近复现时刻取双源锚点：「admin_run_id 名下 disposition 条目」与「同 signal_type 的未收口 signal 条目」两者的最新时间戳；MUST NOT 只锚 disposition created——底层风暴仍在复现（signal `last_seen` 持续刷新）时升级条目会被提前收口。裸升级条目（无 `admin_run_id`，如 evo 族）按条目自身 `last_seen` 判定。
- 写回形态：`handled_by="auto-self-heal"`、`resolve_note` 以「已自愈：」前缀并附安静证据（安静时长与最近复现时刻）；可关闭 `kind ∈ {escalation, signal}` 的条目，写回在排他锁内单次读改写，零写回时文件 mtime 不变。
- `inconclusive_loop`（env 豁免握手族）不在注册表——安静时长不构成其收口证据（安静 ≠ 翻绿），无论安静多久不自愈闭环；其收口走 spec 附着族 `spec_verified` 条件（验证翻绿）。
- 自愈收口后底层故障复发的，由信号冷却/去重机制自然产生新条目，不重开已收口条目。

**扫描、回填与视图**

- 闭环扫描内联于周期巡检执行（spec 附着条件判定与 spec-less 自愈判定双通道），不引入独立线程或定时器；通道一 pending 集为「未 handled 的 kind=escalation ∪ 未 handled 且属 spec 附着条件族的 kind=signal」，两通道互斥不双重判定；单轮扫描复杂度为 O(未闭环告警数)，无可闭环条目时零 IO 开销（不写回 admin_alerts.json，mtime 不变）。
- 存量回填双轨（daemon 启动首轮一次性，异常路径不消耗回填标志、下轮重试）：spec 附着条目按 signal_type ∈ {verify_fail_escalation, blocked_stuck, inconclusive_loop, env_fix_receipt_unverified} ＋ spec 字段推断条件闭环，回填推断条件与在册映射恒一致（inconclusive_loop 按 `spec_verified` 翻绿三态判定、env_fix_receipt_unverified 按 `spec_delivered_adjudicated` 终态严格分支判定，回填与在册条目同走 effective_condition 判定，MUST NOT 回落 terminal_or_unblocked 宽松口径）；无 trigger 字段的 spec-less 条目按 signal_type ∈ 自愈覆盖族推断参与自愈判定，resolve_note 注明存量回填。无法关联或条件无法判定的保持原状，保留「历史遗留」语义。
- 管理员视图按处理状态区分：待处理（handled=False）置顶显著展示，已处理折叠或分区展示、可展开查看 resolve_note 与 handled_at，不与待处理项混排；`handled_by=auto-self-heal` 渲染「已自愈」徽标（与「自动解决」徽标可辨），已自愈条目自然落入已处理视图。安静窗口在 Dashboard 设置页「系统」页签可调（非法值服务端拒绝不落盘）。

## 溯源

- 2026-09-02 史前复原（git:44e1443ba-..2026-09-02） — 迁移期已存在的基线：告警写入时埋点结构化 trigger 字段，周期扫描按闭环判定自动解决；已解决告警折叠展示
- 2026-09-06 add-alert-auto-resolve（spec/archive/2026-09-06-add-alert-auto-resolve） — 固化闭环契约：trigger 结构化埋点、auto-resolve 标注与人工记录保护、巡检内联零开销扫描、启动回填与视图三分组
- 2026-10-25 add-alert-self-heal-marking（spec/archive/2026-10-25-add-alert-self-heal-marking） — 覆盖面从 spec 附着族扩至基础设施瞬态族：签名安静自愈判定（SELF_HEAL_SIGNAL_TYPES 注册表、双源安静锚点、1440 分钟可配窗口）、auto-self-heal 独立写回标识与「已自愈」徽标、spec-less 存量回填推断；收口面限定人工甄别面、不触 disposition 台账
- 2026-10-27 evo-add-signal-subject-terminal-close（spec/archive/2026-10-27-evo-add-signal-subject-terminal-close） — spec 附着条件族的 kind=signal 记录（blocked_stuck 等）纳入主体终态自动收口：判定端 kind 门按条件族白名单放宽、盘点通道 pending 纳入该族信号、写回端 auto_resolve kind 门开至 escalation+signal，收口注记附主体终态/解除时刻；签名安静族、escalation 既有闭环与 stuck 检测卫生逻辑不回归
- 2026-11-08 add-inconclusive-alert-verified-close（spec/archive/2026-11-16-add-inconclusive-alert-verified-close） — spec_verified 条件族：inconclusive_loop 接入验证翻绿自动收口（翻绿状态集 verified/done/pushed、escalation/signal 双 kind 同治、BACKFILL 收录且回填与在册同条件），废除其「永不自动闭环」排除；自愈注册表维持排除（安静≠翻绿），收口注记附翻绿依据与状态变更时刻
- 2026-11-08 add-provider-validation-alert-governance（spec/archive/2026-11-16-add-provider-validation-alert-governance/） — 新增根因标签 cause（封闭枚举、与 signal_type/severity 正交、存量回填）与 superseded 批量失效终态旁路（每根因可判定观测点、model-chain 双半判据、unknown 硬拒、面板「已失效」折叠组与人工撤销面）；auto-resolve / self-heal / terminal-close 语义不变
- 2026-12-05 evo-escalation-terminal-supersede-coverage（spec/changes/evo-escalation-terminal-supersede-coverage/） — env_fix_receipt_unverified 注册进条件注册表（挂 spec_delivered_adjudicated terminal-only 族，创建点既有埋点自动携带锚点）并扩进 BACKFILL_SIGNAL_TYPES 存量回填（回填与在册同走终态严格分支）；收敛核查升级族（verify_regression_missing，spec=None）显式排除自动收口、维持人工裁决出口；宽松族条件与既有注册条目评估行为不变
