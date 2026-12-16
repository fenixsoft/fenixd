# 帮助文档机制覆盖（docs/help/）

<!-- knowledge: capability=help-docs-mechanism-coverage rev=4
     sources=spec/archive/2026-10-04-add-help-docs-mechanism-coverage,spec/changes/restructure-help-docs-ia,spec/changes/rewrite-help-docs-for-users -->

docs/help 帮助文档的机制覆盖面契约：框架演进出的用户可感知机制必须都能在帮助文档中找到可发现的描述与处置入口，文档观测面与代码保持同一代际。各机制自身的业务口径由对应业务域能力页承载，本页只承载文档覆盖契约。

## 规则

- 覆盖判据：用户可感知的重要机制——「验证全绿却停在 testing」「ready 迟迟不派发」「取消后 SPEC 去哪了」「审查误报反复上报」这类用户会遇到、却缺文档解释入口的事项背后的机制——SHALL 在 docs/help 有可发现的描述（新小节或既有小节内段落）。判据是「用户遇到这件事时能否从帮助文档找到解释与操作入口」，不是提交历史是否有记载。
- 读者分层与机制两段式：help 中的机制描述采用**用户视角两段式**——先「用户看到什么 / 该做什么」，再「机制要点」；机制要点以用户词汇表述（状态名、配置键、界面名称、命令），不得含源码符号、源码路径、源码行号、内部 SPEC slug、日志原文与实现史叙事（形态清单见 help-docs 能力「读者身份与写作契约」）。既有「每处附权威代码锚点（file:line 形态）」要求自 rewrite-help-docs-for-users 起被本条取代。
- 源码锚点归属：源码锚点（file:line）、私有符号、内部 SPEC slug、实现史（何时引入、如何修复）归对应**业务域能力页**（`spec/knowledge/domains/<域>/<能力>.md`）的「规则 / 代码锚点 / 溯源」段；help 文档以仓库相对 Markdown 链接指向该能力页（`docs_lint` 对仓库根内既有 `.md` 放行，帮助中心按路径文本渲染、不触发页内切换）。被下沉的细节必须在对应业务域能力页有承接（既有已载者核对确认，缺失者补入）。
- 落位原则：机制描述进其「用户遇到问题时会翻的那一章」——env 豁免握手进验证体系章、瞬断解封进瞬断治理节、取消保持态进生命周期章并与 Dashboard「恢复运行」操作互为入口、质量门禁在 Dashboard 章与验证章交叉承载；禁止集中新建「新机制汇总」章。帮助中心的组织轴是使用场景，不是提交历史（ADR-225）。
- 篇幅纪律：每项机制一段到一小节，先「用户看到什么/该做什么」再机制细节（用户视角两段式）；禁止整段搬运 SPEC 设计文档。长机制（code-fix 车道、质量门禁整链）允许独立小节，但以两段式为上限结构。
- 数值与名称锚点纪律：写进文档的每个缺省值、秒数、上限 MUST 实读代码锚点核对，代码与记载不符时以代码为准；UI 名称（分面 label、页面级页签名、设置页页签数）以前端代码字面为准实读后写入，不凭文本转抄（前端可能继续演进）。数值口径仍只单源呈现（docs_lint 哨兵检查守卫）。
- 特征词口径：覆盖面清单中若特征词本身是源码符号（如 `_cancelled_hold`、`whitewash_violations`），help 侧改用其**用户面名称**（「取消保持」「洗白不变量检查」）并保留可检索的等价描述；知识页（含本页与业务域能力页）保留符号形态。
- 锚点防漂移：新增小节放在相关既有小节之后、不改既有标题文本，既有相对链接与锚点保持有效。
- 结构边界：04-cli 托管态三态表与 bin/ 辅助脚本表是两个独立表格——脚本行不入托管态表，bin/ 表带用途列且含 fenix_cli.py（promote/reflow/activate/review/unfreeze 子命令）等用户可用主要脚本；12-faq 标题编号连续无重复；08 章文档区表述分两层——文档弹窗 5 页签（需求背景/详细设计/任务清单/测试场景清单/验证报告）与 SPEC 详情页页面级 5 页签（运行时间轴/场景结果/Bug 列表/失败截图/Hook），不混排。

## 当前覆盖面

按章的机制覆盖现状（各机制的数值口径见对应业务域能力页；源码符号仅留在知识页，help 侧特征词为用户面名称/等价描述）：

- 05 验证体系：env 豁免 admin 握手两级防线、fastlane 小缺陷轻量通道、judge 重裁决治理与 verdict 缓存、迟到 verifier 结果丢弃、逐测超时门（pytest 单用例硬门 + timeout-allowlist 豁免登记）、infra 失败预算豁免、并行出题产物（parallel_plan → 并行出题 / parallel_plan.json）。
- 07 治理与保障·调度治理规则节：run 止损三件套、瞬断解封渐进恢复（transient_unseal_* 配置键与「瞬断解封」）、信号死法冷却、SPEC 并发在飞守卫、infra 预算豁免对账字段。
- 03 生命周期：取消保持态（原符号 `_cancelled_hold` → help 侧「取消保持」）与「恢复运行」动作。
- 07 治理与保障·保障机制节：stash pop 冲突三分诊（stash 冲突三分诊）、merge-back spec 目录在飞顺延守卫（合回顺延守卫）、relocation writeback 同层修正、请求型信号前置探测与处置回写、告警降噪治理、陈旧悬空超时硬上限。
- 08 Dashboard：四个分面名称（功能开发/代码审查/测试回归/项目架构）、SPEC 详情页页面级页签全集、质量门禁 Card（quality-gates）、运行记录降噪+聚合+向前分页、SPEC 列表筛选 URL sticky、回归分面「自动修复回归问题」按钮、代码审查分面五动作（含 fenix-ignore 注释固化误报裁决与触发受理三态回链）、详情行工具条「恢复运行」。
- 09 配置：配置键以「键｜默认值｜范围｜生效方式」键表行进入全键参考（timeout_overrides、impl_run_budget_max、verify_redo_budget、transient_unseal_* 五键、run_stall_budget_* 三键、max_dangling_seconds、code_review.scope/stall_alert_minutes、review_stall_minutes、mergeback_wip_orphan_grace_minutes、repo_code_review_concurrency、impl_code_review_mode、impl_code_review_lane_timeout_sec），默认值与代码缺省一致。
- 10/11 数据地图：STATE.md 关键内部字段清单（注明 `_` 前缀字段无条件透传持久化）与 `.fenix/` 文件地图收录 parallel_plan.json、fastlane_decision.json、quality-gates.json、architecture/、code-review 分片与 fix-* 台账、spec_delete_request.json、restart_history.jsonl、supervisor_runtime.json、scheduling_kick/ 等。
- 12 FAQ：「烧钱快」条目处置附 run 止损指引（`agents.run_stall_budget_*` 缺省关闭，开启后停滞 run 自动终止）；SPEC 卡 ready 根因按宽松优先级调度口径表述。

## 溯源

- 2026-10-04 add-help-docs-mechanism-coverage（spec/archive/2026-10-04-add-help-docs-mechanism-coverage） — 新建本能力：把文档观测面补齐到与代码同一代际——26 项缺失机制补节（验证链新机制、治理与守护新机制、取消保持态、保障细化、质量门禁整链、会话接入分面、运行记录可读性、code-fix 车道全机制、fenix-ignore 与触发受理回链）、缺失配置键与 STATE 字段/文件地图补全、04/08/12 三处结构修复、UI 名称校准；确立覆盖判据、按使用场景落位、两段式篇幅上限与数值/名称锚点纪律
- 2026-11-08 协作拓扑与会话接入退役批（用户指令，无归档 SPEC，登记见 log.md） — 镜像条款收口：08 Dashboard 覆盖清单收口（会话接入分面退役，观测面与代码同代际）
- 2026-12-03 restructure-help-docs-ia（spec/changes/restructure-help-docs-ia/） — 按章覆盖现状同步分组 IA：原 06/07 两章记账收敛为「治理与保障」篇两节口径，章节锚随文档集分组迁址
- 2026-12-16 rewrite-help-docs-for-users（spec/changes/rewrite-help-docs-for-users/） — 规则段「每处附权威代码锚点（file:line 形态）」改为用户视角两段式（源码锚点 / 私有符号 / slug / 实现史归对应业务域能力页，help 以仓库相对链接指向）；当前覆盖面各章特征词改用户面名称（如 `_cancelled_hold` → 取消保持）并保留可检索等价描述
