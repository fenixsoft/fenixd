# 周期性代码审查 agent

<!-- knowledge: capability=code-review-agent rev=10
     sources=spec/archive/2026-09-24-add-code-review-agent-and-quality-tab,spec/archive/2026-09-27-add-code-review-scope-config,spec/archive/2026-09-29-add-code-review-sharded-out,spec/archive/2026-10-15-add-code-review-run-at,spec/archive/2026-10-28-evo-code-review-vendored-scope,spec/archive/2026-10-30-evo-add-review-night-defer-snapshot-writeoff,spec/knowledge/_inbox/done/memory-distill-unspec-landed-rules.md,spec/changes/narrow-review-fix-loop,spec/changes/add-review-early-exit-takeover,spec/changes/fix-review-429-storm-and-run-at-default -->

项目级周期性代码审查的一等公民 agent 车道：由框架调度层按独立周期配置（触发时点缺省＝自省生效时点 + 30 分钟，错开午夜网关争用）派发，对主树代码逐文件审查并增量落盘，支撑质量分面台账与手动触发。

## 规则

- `code-review` 是一等公民 agent 类型，注册点共四处，缺任一均视为实现不完整：
  - `core/agent_runner/prompt_builder.py` 的 `AGENT_PROMPT_FILES` 含 `"code-review": "code-review.md"`；
  - `core/agent_runner/run_files.py` 的 `RUN_ID_AGENT_PREFIXES` 含 `("code-review-", "code-review")`；
  - `core/config.py` 的 `KNOWN_AGENT_TYPES` 含 `"code-review"`；
  - `.fenix/config.template.yaml` 的 `agents.models` 含 `code-review` 模型分配示例，框架根 `agents/code-review.md` 提示词文件存在。
- run_id 采用 `code-review-<epoch>` 形态；`infer_run_agent_type` 能将其归属到 `code-review`，Dashboard 时间线显示该 agent 类型而非泛型 `agent`。
- 模型分配回退链：`agents.models.code-review` → `self-review` → `administrator` → 默认网关；配置缺失时逐级回退，不静默直落默认网关。
- 触发时点读独立配置键 `admin.code_review.run_at`（本地时间 HH:MM）；键缺失或一切非法取值（非字符串、不可解析字面量、"25:00" 等越界值）回退「`admin.self_review.run_at` 生效值（经 `_validated_run_at`，含其缺省 02:00）+ 30 分钟，跨日回绕（如 23:45 → 00:15）」——保留「跟随自省」的设计意图，只加错开避免午夜自省、知识审计、代码审查三车道同抢网关（429 为账户级限流）；显式配置的合法值原样生效。回退解析由 `ConfigLoader.get_code_review_config` 单源完成，检查点不二次解析；配置脏值不中断巡检。设置页「质量」页签提供该键的触发时点输入（HH:MM），`.fenix/config.template.yaml` 文档化该键。
- 触发时点独立生效、两车道互不连带：自省照常在其生效时点触发，code-review 在其生效时点触发；未到生效时点的巡检轮返回 `before_run_at` 不派发，任一车道触发不连带另一方。
- 审查窗口水位由审查车道自身承载：调度收尾将本轮审查完成时刻写入 `.fenix/code_review_state.json` 的 `last_run_at`（aware ISO8601 本地时区表述，与自省状态文件口径一致；`last_run_date` 自然日防重字段保留）。scope=`window`（缺省）时 `window_start` 优先读该字段；字段缺失（首跑/存量状态）回退读 `.fenix/self_review_state.json` 的 `last_run_at`，再缺失回退 `now - 24h`。`window_kind` 映射不变：读到任一水位（审查自身或自省回退）返回 `last_run`，双缺失返回 `fallback`。
- 巡检循环中 code-review 检查点先于自省检查点执行（自省收尾覆写自身 `last_run_at` 会退化窗口）；时点错开后两检查点在不同巡检轮各自判定，同轮相遇时该次序约束兜底。
- 周期审查派发前做夜间静默窗跨窗顺延判定：派发时刻加近几轮归档 run 实测时长得预计在飞区间，与任一静默窗相交（派发时刻已落窗，或预计结束严格越过尚未开始的窗起点——恰压线视作不相交）即本轮顺延不派发：不写同日防重状态（写入会使顺延当日永不跑）、复位单飞标志（对齐空 manifest 分支既有复位口径），仅留日志 `reason=night_quiet_window_deferred`（含预计区间与下一可派发时刻），窗末后首轮巡检自然重新触发。
- 顺延时长样本取 `.fenix/runs/archive/code-review-*.jsonl` 尾部 run_metrics 行的 `duration_s`，按归档新→旧取最近 3 轮（`NIGHT_QUIET_DURATION_SAMPLE_LIMIT`，与 code-fix 同源常量）样本的最大值（最大值形态：均值对审查时长方差与单调上行趋势系统性低估，10-17 实证低估 33% 死于断窗）；缺字段/负值/非有限数值剔除，可用样本不足 3 取已有样本最大值。无任何有效样本（新装/归档缺失/读取异常）回退「仅判派发时刻落窗」。
- 顺延判定挂点在守卫链尾部、单飞置位之后、manifest 收集与同日防重写入之前：判定 MUST 先于一切副作用（收集走 git 子进程、防重写入会使顺延当日永不跑）。配置读取/解析/取样异常一律按不顺延处理（fail-open，观测失败 MUST NOT 阻断派发主路径）。
- 顺延的窗配置与解析复用 code-fix 车道单源（同键 `admin.code_review_fix.night_quiet_window` 同缺省同解析器），不设第二份窗配置；多窗相交取最晚窗末为「下一可派发时刻」（仅日志文案，实际派发交由巡检自然到达）。与 provider 瞬断冻结不复用（冻结态另有全局冻结闸，本判定只管窗相交）。429 限流重派路径复用同一顺延判定单源，命中顺延时按下一可派发时刻重排重派 Timer，重派不落窗。
- 审查范围经 `admin.code_review.scope` 配置，取值 `window`（缺省）| `full`；非法值（含缺失/类型错误）回退 `window`，不报错中断巡检。两档共用同一套调度守卫（生效 `run_at` 阈值、同一自然日不重复触发、单飞、开关零动作），`review_kind` 均保持 `scheduled`。两档的出题面收集共用 vendored 第三方目录排除（vendored 路径不入 manifest，见 [vendored-review-scope](vendored-review-scope.md)）。
  - scope=`window`：审查对象为 `window_start` 之后合并/产出到主树的 SPEC 所变更的文件集合；window 档按 `full_every_days` 周期到期改跑全仓（`last_full_run_at` 水位判定，见 [review-full-cadence](review-full-cadence.md)）。
  - scope=`full`：审查对象为全仓受控源码文件（`collect_manifest(scope="full")`），经 `max_files` 上限截断；`window_start` 以 None 参与 run，manifest 审计字段如实记录 `full`。
- `admin.code_review.enabled` 为 false 时全链路零动作（不派发、不写任何产物），任意 scope 与 `run_at` 取值下均成立。
- 派发逻辑位于框架调度层（daemon/admin_monitor）；`core/self_review.py` 硬约束不派发 agent。
- 框架侧在派发前算出审查 manifest（待审文件清单）并写入 prompt；manifest 长度是进度 `total` 的权威来源。
- 审查结果以「主产物 + 子代理分片」双轨落盘：主 agent 的汇总写主产物 `.fenix/code-review/out-<run_id>.jsonl`（逐文件追加，不等 run 结束一次性写出），并行子代理各自直写自己的分片 `.fenix/code-review/out-<run_id>-b<N>.jsonl`（`N` 为正整数）；落盘义务为「谁审谁写、审完即写」，不以主 agent 最后统一汇总为唯一落盘路径。
- 分片行的 JSON 结构与主产物行完全一致（逐文件一行，`findings` 为列表，空 findings 行也落盘）；非 `out-<run_id>-b<正整数>.jsonl` 形态的文件不被进度读侧/收尾 ingest/产物硬门任何一侧消费（错名分片由读侧 WARNING 点名，只告警不消费，不放宽发现口径兜错名）。
- 主 agent 不亲自重复审查已派发给子代理的文件；批次分片已落盘后不再重写该批行——同 `file` 重复行以先落盘者为准，读侧按 `file` 去重。
- 收到 `Async agent launched` 类元数据后，主 agent 不得以「等待批次完成通知」为由结束 run：非交互模式下 turn 结束即主进程退出，异步批次结果不可回收。主 agent 必须轮询分片落盘进度并同步推进自己的未派发批次，或不派子代理、全自行逐文件审查。
- 产物硬门（`repo-code-review-gate`）按聚合口径判存在性：主产物与全部分片的有效结果行合计为零（或全部缺失）判整轮失败；任一来源存在至少一行有效行即通过存在性校验（manifest 覆盖率校验口径不变）。
- 消费侧统一经唯一聚合入口取「分片 + 主产物」行，任何一侧不自写 glob 或另立读取口径（聚合与去重细节见 [code-review-progress-visibility](code-review-progress-visibility.md)）。
- 周期审查为纯 LLM 逐文件审查：MUST NOT 调用 `ocr` 或 `bin/ocr_review.py`（该包装器仅供实现期收尾等其他车道使用）；不存在任何「等外部扫描产物」的等待步骤，审完即落盘、全部文件落行即收工。
- 发现准入与已报标题对照（narrow-review-fix-loop，与台账准入门同规则、两处同源表述，口径细节见 [review-ledger-admission](review-ledger-admission.md)）：
  - `agents/code-review.md` 含「发现准入」段（位于「严重度」之后、「输出契约」之前）：审查器只上报 `critical` / `major`，或 `minor` 且 `category` ∈ {correctness, security}；`info` 档废除；导致错误行为的健壮性/一致性问题按 `correctness` 上报；风格、命名、注释与 docstring 准确性、与包内惯例或口径的一致性、防御性检查是否冗余、同值常量是否收敛、结构是否便于维护即使成立也不落盘。该段声明覆盖上文「审查维度」「严重度」的报告口径；五维审查维度列表与结果行模板（含 severity 枚举字面量）不变，输出契约、落盘纪律、429 处置、忽略标记条款不变。入账门是硬保证，提示词收窄不替代入账门；
  - 派发时框架从台账生成已报标题对照文件 `.fenix/code-review/recent-titles-<run_id>.json`（`build_recent_titles`：按 `file` 分组，取 `last_seen_at` 近 30 天、任意 `status` 的条目标题（含 `alias_titles`），每文件最多 20 条按 `last_seen_at` 倒序，临时文件 + rename 原子写）；detail 增 `recent_titles_path` 键，prompt_builder 单趟填充 `{recent_titles_path}`；
  - 提示词「已报标题对照」条款：上报某文件前先查该文件已报标题，指向同一问题的（换措辞亦算）不报；派发子代理时把该批文件的已报标题内联进子代理 prompt；
  - 生成失败降级为空对照文件并 WARNING、不阻断派发；run 收尾（success 与 error 任一终态）在 finally 删除该文件（`_cleanup_recent_titles`），删除失败只 WARNING。
- 进度结构为 `{running, review_id, review_kind, total, done, current}`；`running` 判定基于该 run 产物 `.fenix/runs/<review_id>.jsonl` 末行是否属终态集合（对齐 runs 口径全量：`result`/`error`/`interrupted`/`cancelled`/`frozen-terminated`/`superseded`/`gate-blocked`），非终态再叠加 stale 阈值兜底；不以「产物/manifest 文件是否存在」近似判定（否则已取消/停机的 run 永远显示运行中，手动触发 409 守卫恒真）。
- 续审接管条款（`agents/code-review.md`「续审接管（条件式）」段，位于「分批与并行」之后、「落盘纪律」之前；判定与接管机制见 [review-early-exit-takeover](review-early-exit-takeover.md)）：接管派发的续审 run 的 prompt 经 `{takeover_plan_path}` 占位符条件渲染本段，占位符为空串时整段不渲染（prompt 与无接管形态逐字节一致）。条款内容：批次计划已由框架按上一 run 未派发批写定于注入路径（即本 run 的 `plan-{run_id}.json`），直接按计划派发、不得重写 / 追加 / 合并批次（框架代履行「批次计划先于派发」义务）；上一 run 在分片未派完时结束回合，本 run 全部子代理同步派发（`run_in_background: false`）并轮询分片直到聚合行数覆盖 manifest，不得在分片未齐时结束回合；再次早退会计入连续早退信号。
- 429 风暴止损为「停派不自审」（`agents/code-review.md`「429 处置」止损线）：连续 3 个及以上子代理在派发后 60 秒内死于 429 时，立即停止派发子代理、等待并收齐已派出分片（已落盘分片不再重审），**MUST NOT 由编排者自审剩余文件**；按既有落盘纪律收尾并在完成统计行末追加 `[review_429_storm=true; failed_shards=<n>]`，剩余批次由框架按计划缺批接管续审。等待期自审指令（「亲自审查未派发文件」「期间继续自审未派发文件」）限定止损触发前适用，止损触发后只保留轮询分片、照常落盘、不以等待为由结束回合。条款全文与框架侧标记消费见 [repo-review-concurrency](repo-review-concurrency.md)，收场降格与续审见 [review-coverage-gap-enforcement](review-coverage-gap-enforcement.md)。
- 取消复用既有 run 取消机制（写 `.fenix/cancel_run_request.json` 旗标由 daemon 消费），不另立通道；取消后 run 终止，已落盘的部分结果保留。cancel 终态不做产物抢救（框架不自动补账）；人工 cancel 后带完整产物时先验证 out 文件再动手补账——走 `_read_code_review_out(None, root, run_id)` 读取 + `upsert_findings(review_kind="scheduled")` 落账，`scheduled` 不触发快照核销，无白洗风险。

## 溯源

- 2026-09-24 add-code-review-agent-and-quality-tab（spec/archive/2026-09-24-add-code-review-agent-and-quality-tab） — 新建周期代码审查 agent：类型四处注册与模型回退链、自省同源周期调度、manifest 驱动逐文件增量落盘、真实进度与取消。
- 2026-09-27 add-code-review-scope-config（spec/archive/2026-09-27-add-code-review-scope-config） — 审查范围经 `admin.code_review.scope` 扩为 window/full 两档（共用调度守卫），设置页「质量」页签新增「审查范围」下拉（当期审查/全库审查，非法回退 window）。
- 2026-09-29 add-code-review-sharded-out（spec/archive/2026-09-29-add-code-review-sharded-out） — 产物落盘契约扩为主产物+分片双轨直写（落盘义务「谁审谁写」），追加禁 async 等待收工条款与产物硬门聚合口径；进度/台账/硬门三侧改聚合消费（读侧口径另立 code-review-progress-visibility 页）。
- 2026-10-15 add-code-review-run-at（spec/archive/2026-10-15-add-code-review-run-at） — 触发时点与窗口水位同自省解耦：触发时点读独立键 `admin.code_review.run_at`（缺失/脏值回退自省 run_at，解析单源收口），窗口水位改由 `code_review_state.json` 的 `last_run_at` 自承载（回退自省水位、再回退 24h）；检查点先于自省的次序约束保留；设置页质量页签新增触发时点输入。
- 2026-10-28 evo-code-review-vendored-scope（spec/archive/2026-10-28-evo-code-review-vendored-scope） — scope 两档出题面收集加装 vendored 第三方目录排除（收集层单表生效，规则细节另立 [vendored-review-scope](vendored-review-scope.md) 页），非 vendored 路径收集行为不变。
- 2026-10-30 evo-add-review-night-defer-snapshot-writeoff（spec/archive/2026-10-30-evo-add-review-night-defer-snapshot-writeoff） — 新增周期审查派发跨窗顺延：预计在飞区间与夜间静默窗相交即顺延（不派发、不写同日防重、复位单飞、日志 reason=night_quiet_window_deferred）、近 3 轮归档时长样本策略（对齐 code-fix 同源常量）、无样本回退仅判落窗、判定挂点先于副作用（manifest 收集与防重写入之前）。
- 2026-10-30 evo-review-night-window-resume-hardening — 顺延时长估计由近 3 轮均值改为取最大值（均值对时长方差与上行趋势系统性低估）；writeoff-pending 待核销锚驱动剃余续审（台账侧规则详见 [code-review-items](code-review-items.md)）。
- 2026-11-04 memory-distill-unspec-landed-rules（spec/knowledge/_inbox/done/memory-distill-unspec-landed-rules.md） — 周期审查规则改写为纯 LLM 逐文件审查（废除「ocr 辅助手段可降级」条款，MUST NOT 调用 ocr/bin/ocr_review.py）；取消条款补 cancel 终态不自动抢救与人工补账路径（验证 out 后 _read_code_review_out + upsert_findings(scheduled)）。
- 2026-12-18 narrow-review-fix-loop（spec/changes/narrow-review-fix-loop） — 新增「发现准入与已报标题对照」：提示词「发现准入」段收窄上报口径（与台账准入门同源、info 废除、评判类不落盘）、派发前生成 recent-titles-<run_id>.json 对照文件（30 天窗/任意 status/每文件 20 条倒序含 alias_titles/原子写）并经 {recent_titles_path} 注入 prompt、生成失败降级空文件不阻断派发、success/error 双路收尾清理
- 2026-12-20 add-review-early-exit-takeover（spec/changes/add-review-early-exit-takeover） — 新增「续审接管（条件式）」提示词条款（{takeover_plan_path} 占位符条件渲染，空时整段剥除与无接管形态逐字节一致）：框架预写计划不得重写、同步派发（run_in_background: false）、轮询到全覆盖；判定与接管机制归 [review-early-exit-takeover](review-early-exit-takeover.md)，本页只登记提示词条款
- 2026-12-21 fix-review-429-storm-and-run-at-default（spec/changes/fix-review-429-storm-and-run-at-default） — 触发时点缺省回退改「自省生效值 + 30 分钟（跨日回绕）」（原与自省同点触发，午夜三车道同抢网关酿成 429 风暴）；提示词「429 处置」止损线改「停派不自审」并收口等待期自审指令限定止损触发前适用（条款细则归 [repo-review-concurrency](repo-review-concurrency.md)，收场续审归 [review-coverage-gap-enforcement](review-coverage-gap-enforcement.md)）
