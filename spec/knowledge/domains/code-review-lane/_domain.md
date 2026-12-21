# 代码审查
> 最后更新：2026-12-21 12:11 UTC+8

代码审查域：周期性代码审查 agent 车道（注册/调度/夜间静默窗跨窗顺延/scope 两档/出题面 vendored 目录排除/分片直写落盘/进度聚合可观测与停滞告警/停滞看门狗自动收走）、审查发现台账与项目页质量分面（含手动触发受理回链与三态分派反馈/全仓快照核销两档资格/部分覆盖待核销锚与剃余续审）、全仓兜底周期（full_every_days 到期改跑全仓档、覆盖完整水位与设置页可调）、审查台账准入门（major+ 或 correctness/security 的 minor 有限缺陷集/入口丢弃计数/入账统计透出）、审查发现转修复 SPEC 生成、全仓审查并发约束与 429 三层节流（缺省降档/跨 run 记忆折减/run 内记忆条款与风暴告警/止损停派不自审、收场按覆盖缺口沿 tick 通道续审）、覆盖缺口终态降格与续审武装（批次计划声明收尾对账/风暴止损收场强制降格 gap_kind=review_429_storm）、早退机械判定与同迭代即时接管（计划缺批 ∧ 成功终态/锚 gap_kind 分类/批次计划接管/连续早退信号/风暴收场不判早退不即时接管）、全仓审查 429 限流终局自动续跑（剃余续跑/核销覆盖门/触发防叠加）、实现期收尾 ocr 审查（异步车道 + testing 出口 join 门）及其配置、调优、写路径授权、运行中心跳与时间轴可见性。

## 能力页

| 能力页 | 简介 | 更新时间 |
| --- | --- | --- |
| [code-review-agent](code-review-agent.md) | 周期性代码审查 agent（类型注册/独立触发时点缺省自省生效值+30 分钟跨日回绕/夜间静默窗跨窗顺延/窗口水位自承载/主产物+分片双轨落盘/禁等待收工/硬门聚合口径/进度取消含 cancel 不自动抢救与人工补账/纯 LLM 逐文件审查不调 ocr/scope 两档/发现准入与已报标题对照/续审接管条款/429 风暴止损停派不自审） | 2026-12-21 12:11 |
| [review-ledger-admission](review-ledger-admission.md) | 审查台账准入门（major+ 或 correctness/security 的 minor 有限缺陷集/regression- 豁免/defect、all 两档配置与回退/入口丢弃计数 skipped_admission/ingest-stats 落盘与读侧透出/与 severity 门限正交） | 2026-12-18 13:37 |
| [vendored-review-scope](vendored-review-scope.md) | 出题面 vendored 目录排除（thirdparty/third_party/vendor 目录段精确匹配/单表派生两档自动生效/提示词如实化/fenix-ignore 上游同步标注第二道防线） | 2026-10-28 00:13 |
| [code-review-progress-visibility](code-review-progress-visibility.md) | 审查进度聚合读侧与停滞告警（三侧聚合唯一入口/file 去重/零进度 admin 告警） | 2026-10-03 04:59 |
| [review-run-stall-watchdog](review-run-stall-watchdog.md) | 审查 run 停滞看门狗（双判据停滞判定/自动取消/急救落账/单 run 去重告警） | 2026-10-03 05:58 |
| [code-review-items](code-review-items.md) | 审查发现台账 items.jsonl（指纹去重 + 同文件邻域标题相似合并两级去重、终态相似命中新建复发条目写 `recurrence_of` 而精确命中终态只计复发/severity 不参与指纹/写读双归一/全仓快照核销两档资格与观测集跨链累计及链内新入账保护带/部分覆盖待核销锚与剃余续审含巡检 tick 即时消费/ignored 双出口含拒绝出口） | 2026-12-19 20:46 |
| [code-review-quality-tab](code-review-quality-tab.md) | 项目页审查质量分面（问题表格/手动触发/真实进度/生成修复 SPEC） | 2026-10-03 04:59 |
| [code-review-trigger-ack](code-review-trigger-ack.md) | 手动触发受理回链（daemon 三态落盘/GET run-result/POST 受理窗口守卫/前端受理等待态分派反馈） | 2026-10-06 07:14 |
| [code-review-spec-generation](code-review-spec-generation.md) | 审查发现转修复 SPEC 生成（复用既有链路/fix-cr 命名消解/幂等） | 2026-10-03 04:59 |
| [repo-review-concurrency](repo-review-concurrency.md) | 全仓审查并发单键双通道约束与 429 三层节流（缺省 2 三同源面一致、跨 run 记忆折减至 1、run 内记忆条款并存按更严格者执行、429 风暴双告警通道、止损停派不自审与收场按覆盖缺口续审含自审占比留痕，与 SPEC 审查并发独立） | 2026-12-21 12:11 |
| [review-coverage-gap-enforcement](review-coverage-gap-enforcement.md) | 全仓审查覆盖缺口终态降格与续审武装（缺口 >2% 降 partial + 告警 + coverage_gap 锚武装续审、重派递增 attempts 达上限清锚升级、批次计划声明与「计划缺批」收尾对账、429 风暴止损收场强制降格 gap_kind=review_429_storm 含阈值下强制；核销观测集与覆盖门同链累计、链内新入账保护带的导航口径） | 2026-12-21 12:11 |
| [review-full-cadence](review-full-cadence.md) | 周期审查全仓兜底周期（full_every_days 配置键与回退/last_full_run_at 本地日历日差到期判定/共享收集函数到期分流改跑全仓档三路径同口径/首夜一次性全仓/收尾核销解锁判定点单源写水位只进不退/设置页数字框与 template 注释登记） | 2026-12-20 20:12 |
| [review-early-exit-takeover](review-early-exit-takeover.md) | 全仓审查早退机械判定与同迭代即时接管（计划缺批 ∧ 执行成功终态纯机械判定含 429 止损排除项/锚 gap_kind=early_exit 与 undispatched_batches/run_metrics 行/worker 同迭代锚消费 ≤60s 含守卫回退与不递归/write_takeover_plan 缺批 ∩ 剩余 + 尾批预写与 takeover_plan_path 条款注入/连续 2 早退 code_review_early_exit info 信号同日去重不触发重派/风暴收场不判早退沿 tick 续审） | 2026-12-21 12:11 |
| [repo-review-ratelimit-resume](repo-review-ratelimit-resume.md) | 全仓审查限流终局续跑（429 归因双源/双车道共享重派消费/剃余续跑/核销覆盖门/open 阈值防叠加） | 2026-10-06 07:14 |
| [impl-code-review-gate](impl-code-review-gate.md) | 实现期收尾代码审查（总开关/run 级 provider 注入/报告契约/降级） | 2026-10-03 04:59 |
| [impl-code-review-setting](impl-code-review-setting.md) | 实现期审查开关配置（verify.impl_code_review 语义与设置页读写） | 2026-10-03 04:59 |
| [impl-code-review-tuning](impl-code-review-tuning.md) | 实现期审查调优参数（单请求超时/并发/力度） | 2026-10-03 04:59 |
| [impl-code-review-writepath](impl-code-review-writepath.md) | 验证进度写路径纪律与 --add-dir 授权矩阵 | 2026-10-03 04:59 |
| [impl-code-review-gate-readback](impl-code-review-gate-readback.md) | 审查报告读侧判读归属 | 2026-10-03 04:59 |
| [impl-ocr-parallel-lane](impl-ocr-parallel-lane.md) | ocr 异步审查车道 run_impl_ocr（指纹绑定/独立硬超时/增量游标） | 2026-10-03 04:59 |
| [impl-ocr-join-gate](impl-ocr-join-gate.md) | testing 出口 ocr join 门（双绿放行/gate 档打回上限 1 次/advisory 档） | 2026-10-03 04:59 |
| [ocr-lane-liveness-heartbeat](ocr-lane-liveness-heartbeat.md) | ocr 车道运行中心跳（≤60s progress/孤儿探针相容） | 2026-10-03 04:59 |
| [timeline-ocr-lane-visibility](timeline-ocr-lane-visibility.md) | 时间轴 ocr 车道可见性（节点身份/审查区间摘要/停等注记） | 2026-10-03 04:59 |
