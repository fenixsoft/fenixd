## 2026-11-02

### 知识真相源
- audit 疑点升级待人工（聚合）：29 条待人工仲裁（最长龄期 84 天），请人工按指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后恢复自动复核（已降频为每周一拍、欠账仍在）

## 2026-11-03

### 浪费
- **API 停滞 11 run 合计 92 分钟纯等待，升级接线窗内未生效**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：窗口内 11 个 run 累计 API 停滞约 5530 秒（≈92 分钟）纯等待，零失败零金额损失，损失面全在墙钟；最重单 run 停滞 1219.5 秒占其 1355.7 秒时长的 90%，最长单轮 513.1 秒。
  - 证据：数据摘要第 6 节 11 行 api-stall（单轮超 60 秒的 API 往返停滞）聚合行相加得 5529.8 秒；抽 4 个 run 回源 run_metrics（run 终态指标行）原始值吻合：impl-move-distill-trigger-to-push-1793590053-a1（move-distill spec 的实现首派）latency_stalls=5/latency_max=412.94、planner-plan-move-distill-trigger-to-push-1793590053-a1（同 spec 的规划 run）stalls=4/max=513.095、spec-review-fix-distill-observation-gaps-797d21-1793594658（fix-distill spec 的评审 run）stalls=9/max=297.91、code-fix-1793561792（code-review 台账修复 run）stalls=0；窗内 admin 信号面 0 条 api_round_stall_escalated（停滞升级信号）。
  - 调查评估：在 move-distill-trigger-to-push 与 fix-distill-observation-gaps 两 spec 的规划/实现/评审车道暴露。已核实事实：停滞计数与最大值抽 4 run 逐项吻合终态指标行（合计未逐行重算——终态行无 total 字段，样本和出自事件侧聚合，故合计按第 6 节聚合行口径转引并如实标注）。根因未定、多假说并存：网关排队/长上下文/本地网络（2026-11-02-evo-add-api-stall-disposition-closeout 的非目标原文留三假说待留痕积累），不据单一假说给修复方向。与存量关系：停滞分级与第 6 节聚合行出自 2026-10-30-evo-api-stall-signal-grading，升级信号+失败零进度受控重试+终态 latency 透传出自 2026-11-02-evo-add-api-stall-disposition-closeout（21:55 归档入库，提交 1b1590634）——窗内全部停滞 run 结束于 13:31 前，早于归档时点，且 03:48/12:17 两条 stale_code 信号（daemon 持旧代码自愈链）在证 daemon 当日中午仍持旧代码，故本窗停滞未被升级面覆盖属时序而非缺口（接线实际装载时刻未核实）。结论：观测与处置面存量已闭环，本条仅留痕当日实损并立一个可证伪预期。
  - 建议：下窗若再现单轮超 300 秒停滞，核对 admin 信号面是否出现 api_round_stall_escalated，验证 21:55 接线经陈旧自愈重启后真实生效；若连续两窗停滞依旧而无升级信号，再按信号面接线缺口立项排查，不预设停滞根因。

- **蒸馏同件三派两空转，落库延迟 165 分钟并留无终态残留**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：同一归档件的知识蒸馏三派才落库，首派到落库跨 165 分钟，两次空派发 rounds=0（LLM 成本≈0），并产生窗内唯一无终态残留账目（runs 统计「无终态残留: 1」即此件）。
  - 证据：runs/archive/knowledge-distiller-2026-11-02-fix-frozen-scenario-dict-salvage-1793587613.jsonl（首派档案）全文仅一行 started（10:46:53，rounds=0，无终态行）；同件 1793597114 号档案记 started 13:25:14 后同秒被 interrupted，reason=startup terminal-state sweep（daemon 启动时对无终态 run 的终态清扫）；成功落库为提交 1998cbf35（13:31:19，[fenix] knowledge: distill，触及 spec/knowledge/ 多个知识页）。
  - 调查评估：在蒸馏车道消费 fix-frozen-scenario-dict-salvage（已归档的冻结场景修复 spec）时暴露。已核实事实：两次失败尝试 rounds=0，第三次 13:31 落库成功，无终态残留与 interrupted 各有一次在档。根因分层：第二次有直接记录——13:25 的 daemon 启动清扫把与启动同秒刚派发的蒸馏 run 判为启动前残留并中断（重启本身由清扫行在证；「13:19 merge fix-distill-observation-gaps 动了 core/ 触发陈旧自愈重启」属推断未核实）；第一次死因未定（无终态无中断行，假说：当时早死路径未落任何终态/中断行）。与存量关系：无终态残留 D4 对账桶（self_review 的 stale 桶）已能识别此类残留，但启动清扫对「重启窗口内同秒新派发」无豁免、蒸馏器早死路径无终态兜底落行。结论：单次损失极小，但属重启竞态复发行，敞口=每次陈旧自愈重启撞上新派发即再现。
  - 建议：startup sweep 对 daemon 停机/启动窗口前后数秒内新派发的 run 豁免或改记 pending 而非 interrupted；蒸馏器无论何种早死路径都补写终态行，消除 stale 桶残留。

### 失误
- **impl 收尾两处形态失配，48 分钟 run 被硬门拒收重派**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：move-distill-trigger-to-push 的实现首派跑满 2895.5 秒（48.3 分钟、323 轮）在终点被产物硬门拒收，重派 a2 花 95 秒、6 轮补账过闸；交付未损（首派 12:12-12:14 的任务组提交全数进入 merge 798d3eebe），净损失约一次重派周期。
  - 证据：a1 jsonl 末行 gate-blocked（终态被产物硬门拒收）reason=task_gate，error=「exit 0 但已完成任务与 TaskUpdate 记录不一致：done_ids 未覆盖已勾选任务 2.3」（台账勾选与完成记录失配）；同分钟 12:15 admin 信号 quality-gates-form-drift 记 .fenix/verify-progress/move-distill-trigger-to-push/quality-gates.json 的 interaction-contract 门写 status='pass' 越枚举（合法值 'passed'），12:17:20 该文件已被 a2 改写为 'passed'（在证）；metrics 行 task_stall.completed_tasks=12 对 remaining_tasks=13。
  - 调查评估：在 move-distill-trigger-to-push 实现收尾时暴露。已核实事实：拒收原因行、枚举漂移信号、a2 补账时长（94.95 秒/6 轮）、补正后文件四点闭环。根因：收尾时 tasks.md 勾选与 TaskUpdate done 记录失配，叠加质量门状态词形漂移（pass/passed 混写）；agent 自述「result gate 自检通过（exit 0）」与框架硬门口径不一致——run 内自检不覆盖这两项对账，失配只能靠框架门在终点拦下。与存量关系：task_gate 硬门与 quality-gates-form-drift 信号两道守卫均按设计工作（拒收/放行提示），无 SPEC 缺口；pass/passed 词形混写在 fast-track 结果面已是再犯惯性点。结论：一次性执行失误、守卫有效，代价是终点拒收重派而非 run 内自纠。
  - 建议：implementer 收尾自检命令补两项对账（tasks.md 勾选 ↔ TaskUpdate done_ids、quality-gates 状态枚举合法值校验），使同类失配在 run 内自纠而非终点拒收重派。

### 可改进
- **纯文本轮通胀再犯触发新维度首报，响应端未定义**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：code-fix 车道（code-review 台账修复）一个成功收尾的 run 105 轮中 53 轮为纯文本轮（无工具调用，占 50.5%），触发离群新维度阈值；该形态 10-17 窗已现一次（204 轮中 61%），复发敞口为每窗可能再烧一轮演化复核注意力（10-17 条目曾白跑一轮复核）。
  - 证据：run_metrics 原始行 turns=105/text_turns=53/duration_s=676.9/latency_stalls=0（code-fix-1793561792）；evo-refine-midflight-outlier-dims（离群维度细化 spec，在 spec/changes/ 未归档）proposal 背景段载 10-17 窗 code-fix turns=204 中 125 轮纯文本（61%）同型记录；该 spec 三组任务已全勾、verification-report.md 在。
  - 调查评估：在 code-fix 台账修复车道暴露，由新落地的纯文本轮离群维度首报命中。已核实事实：本窗命中行与 10-17 窗形态同型，均无 API 停滞伴生（stalls=0），指向模型输出行为漂移假说（该 spec 原文口径），根因未定不预设。token 面不可量化：该车道 run_metrics 的 input_tokens=0，计量缺失。与存量关系：检测端已闭环（维度细化 spec 全勾待归档），提案自述命中后「仅进自省摘要」零自动动作——响应端无定义；该 spec 任务 2.1 已落 run_metrics model 字段，可支撑模型版本对照。结论：观测闭环、响应缺口，值得随归档收尾补一跳。
  - 建议：为 text_turns 维命中定义最小响应：连续 ≥2 窗同车道命中时按 model 字段对照模型版本并做提示词收敛试验，单窗命中仅留痕；可并入 evo-refine-midflight-outlier-dims 归档收尾或独立小 spec。
- **arbiter 手工唤起 Administrator 与 spec 冻结竞态无预检，run 秒死空壳产噪声**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：manual-intervention 唤起 Administrator 处置时，spec 恰处 frozen 态（或唤起与冻结同窗竞态）则 run 派发即被 frozen-terminated（0 轮空壳），留 pending disposition → 孤儿看护兜底升级人工告警（噪声）。已合并的 fix-escalation-chain-watchdog-yield-gaps 只治链头派发路径（_run_admin_phase frozen 预检）与链成员空壳不计配额；手工唤起路径不在链上，未覆盖。
  - 证据：fenix-harness.log 2026-11-03T11:13:05-06Z 两次 frozen-terminated 空壳（11:13:05.198 链头派发 4385、11:13:06.021 manual-intervention 唤起 4386，均 0 轮即被冻结击杀）；admin_alerts.json id=36ce0eb408ea（孤儿升级告警）/58a6bebc956d（4386 残留 pending）；arbiter 台账 arb-ledger-1793705465700 scene_snapshot「两个 admin run（4385/4386）为 frozen-terminated 空壳」。
  - 调查评估：候选方向——(a) 唤起入口加 frozen 预检（与链头预检同型闸门，frozen 时拒绝派发并明确回执）；(b) 竞态窗内 frozen-terminated 空壳不产 pending disposition（视为未尝试）。改动点在 manual-intervention 唤起入口（Fenix Harness 手工唤起 Administrator 路径）。注意与 arbiter 禁立项治理（add-arbiter-gap-todo-routing）边界互补：本条是唤起通道自身防护，非 arbiter 动作面。
  - 建议：立项小 spec 治手工唤起路径 frozen 预检（方向 a 优先，b 作防御纵深），消 pending 空壳与孤儿告警噪声。

## 2026-11-04

### 浪费
- **API 停滞 58 run 合计 370 分钟纯等待，恶化 4 倍且 success 豁免面按设计工作**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：窗口内 58 个 run 累计 API 停滞（单轮 API 往返超 60 秒的等待段）约 22224.9 秒 ≈ 370 分钟，为上窗 92 分钟的 4 倍；最重单 run（impl-add-escalation-chain-admin-arbiter 首派）停滞 2456.5 秒占其 3.35 小时时长的 20%、费用 41.55 美元为同组中位 21.7 倍，最长单轮 462.7 秒；零失败零交付损失，损失面全在墙钟与轮次。
  - 证据：数据摘要第 6 节 58 行 api-stall 聚合行逐行回源 .fenix/runs/archive/ 对应档案终态 run_metrics（run 档案末尾的指标行）：52/58 为 success 终态、53/58 模型字段为 glm-5.3-flash；latency_max（单轮最长 API 往返）超 300 秒升级线的仅 3 个——planner-judge-add-escalation-chain-admin-arbiter-1793688640-a1（463 秒）、evo-1793636167（420 秒）、planner-plan-add-knowledge-inbox-pipeline-1793697665-a1（331 秒）——且全部 success 终态。
  - 调查评估：在多 SPEC 交付日的六车道（impl/planner/spec-review/admin/code-fix/evo）普遍暴露。已核实事实：58 行合计按聚合行口径相加（终态指标行无 total 字段，与上窗同口径转引并如实标注），抽档案核对终态与 latency_max 吻合；admin 告警面窗口内 api_round_stall_escalated（API 停滞升级信号）零出现。根因未定、多假说并存（网关排队/长上下文/本地网络，2026-11-02-evo-add-api-stall-disposition-closeout 归档件留痕三假说不预设）。与存量关系：core/admin_monitor.py:3392 的 _check_api_round_stall_escalated 检测面（closeout 2.1 交付，判据 latency_max>300 秒与 core/agent_runner/latency.py:43 的 STALL_ROUND_ESCALATE_SECONDS 单源）本窗已在运行（daemon 最后一次 23:48 本地启动装载现行代码），零信号的原因是检测面第 3449 行的 success 终态豁免——「曾停滞但正常完成」的 run 不升级人工面（monitor-escalated-signal-negative-controls 修复的有意设计）。结论：上窗条目「若连续两窗停滞依旧而无升级信号，再按信号面接线缺口立项排查」的可证伪预期被本窗证据修正——接线无缺口，无升级信号是设计使然；真实敞口是停滞对成功收尾的 run 无任何缓解动作，纯烧墙钟，且体量恶化 4 倍。本条按车道微调对账既有蒸馏规则（api-stall 分级与处置面均已入库），只留痕实损与修正预期框架，不重复立项升级信号面。
  - 建议：不再以「升级信号是否出现」作为停滞浪费的验证锚（success 豁免使其对成功 run 天然沉默），改在 cost-observability（成本观测域）为停滞聚合定义常规出口：连续两窗合计超阈值时按 run_metrics 的 model 字段做模型版本对照与提示词/provider 路由收敛试验（53/58 已有 model 字段可支撑），替代逐窗人工对账。

- **stale 自愈 4 次计划内重启全数硬杀在飞 run，6 个 run 约 114 分钟作废**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：当日 stale_code_selfheal（daemon 检测到磁盘代码比进程内存旧、自动计划重启的自愈链）触发 4 次计划内重启（本地 18:11:38、22:33:34、22:45:36、23:08:11），drain（关停前等待在飞 run 收尾的排水窗口）50/50/50/29 秒全数未能等到自然收尾，6 个在飞 run 被 SIGTERM 或启动扫描终结：51.5 分钟 impl（add-knowledge-inbox-pipeline 首派）、14 分钟 impl 与 13.7 分钟 planner-plan 与 96 秒 admin（均为 add-arbiter-gap-todo-routing 同件或同窗）、11.9 分钟 impl（正在跑全量回归后台任务时被杀、Exit 143）、22 分钟 impl（被启动扫描补写 interrupted）——纯 run 时间损失约 114 分钟（impl 99 + planner 13.7 + admin 1.6），另烧全部重派；交付零损失（worktree 分支保全、重派 6 分钟即收尾）。
  - 证据：fenix-harness.log 四组「Shutting down.../Drain finished after 50s（或 29s）, remaining runs:[…]/Sent SIGTERM to running agent/fenix-harness stopped」行（10:11:38Z、14:33:34Z、14:45:36Z、15:08:11Z，各接 3 秒级重启）；六个 run 档案尾部终态行逐一度核：impl-add-knowledge-inbox-pipeline-1793697665-a1 与 impl-add-arbiter-gap-todo-routing-1793715648-a1、planner-plan-add-arbiter-gap-todo-routing-1793715648-a1、admin-stale-code-governance-activation-window-1793716373 为 interrupted（reason=daemon shutdown），impl-add-arbiter-gap-todo-routing-1793716475-a1 为 error Exit code:143（141 轮后后台任务 task_updated status=killed），impl-add-arbiter-gap-todo-routing-1793717195-a1 为 interrupted（reason=startup terminal-state sweep）；首次重启前 14:29:02Z 有 stale_code_selfheal WARNING（磁盘 core/** mtime 超 baseline）+300 秒边沿等待行；drain 期间 checkpoint broadcast 3/3 全无响应后硬杀。
  - 调查评估：在 add-knowledge-inbox-pipeline 与 add-arbiter-gap-todo-routing 实现车道暴露，根因是交付密集日的结构性交互：当日 5 个以上 SPEC 交付均动 core/（escalation-chain、judge-repair、watchdog-yield、register-revise、arbiter-gap 等），每次 merge 后 daemon 检测 stale 即计划重启，重启必然撞上下一批在飞 run。已核实事实：重启决策与 drain 窗口值均出自日志原文；排水窗口量级受 agents.run_drain_max_seconds（缺省 60 秒，core/config.py:1930）控制，与 LLM run 单轮时长（本窗 API 往返常态 60-462 秒）结构性失配，窗口内自然收尾近乎不可能；restart checkpoint 广播（reason=planned restart 旗标）为 best-effort 无响应语义，3/3 零响应。次生噪音：同 spec 双 worktree 并存（.claude/worktrees/impl-add-arbiter-gap-todo-routing-1793715648 与 -1793715649）使 find_worktree_by_spec 歧义 4 次 WARNING、preserve 保全降级记 branch='none'，产物靠 drain-preserve checkpoint 提交与 cleanup 保护集兜住。与存量关系：stale-selfheal-cooldown（300 秒边沿防抖）与本窗 add-arbiter-gap-todo-routing 刚交付的 restart_request 机制（core/signals.py 等，JSON reason/origin/date 防重语义，提交 a9557cf02）治理的是「重复重启」，未覆盖「重启打断在飞」。结论：系统性缺口非一次性失误——交付密集日每个动 core/ 的交付都要付一轮打断-重派税，交付零损失全靠 worktree 保全链兜底。
  - 建议：立项小 spec 治排水-在飞失配：①把 run_drain_max_seconds 提到与 LLM 轮长对齐（≥300 秒）并在 drain 期间感知在飞 run 的后台任务（如全量回归）等待任务边界再放行；②重启前对在飞 run 统一落 WIP checkpoint（复用 drain-preserve 机制）后即停，新进程按 checkpoint 续做而非整体重派；③同 spec worktree 唯一性约束（重派复用既有目录而非新播种），消除命名歧义导致的 preserve 降级。

### 可改进
- **startup sweep 无在途判据，当日两起错杀 62 分钟与 22 分钟在跑 run**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：startup terminal-state sweep（daemon 启动时对尾部无终态事件的 run 档案补写 interrupted 标记的扫描）当日错杀两个实际在途的 impl run：watchdog-yield-gaps 首派（20:12-21:14 跑 62 分钟，21:14:53 被 sweep 补 interrupted，与 worktree 收尾提交 aab45e481 同分钟，产物靠分支入库救回、账面失真）；add-arbiter-gap-todo-routing 第三派（22:46 派发跑 22 分钟，23:08:48 被打断后重走 merge）。复发敞口=每次 stale 自愈重启撞上在途 run 即再现（当日 2 起，上窗蒸馏车道 1 起），单次代价约一个完整实现 run（当日实测 22-62 分钟）。
  - 证据：两 run 档案尾部 interrupted（reason=startup terminal-state sweep，13:14:53Z 与 15:08:48Z）；sweep 实现 core/agent_runner/liveness.py:361 sweep_runs_without_terminal_state——判据只有「尾部无终态事件」，docstring 明示「孤儿 claude 进程存活不阻塞补写」，无停机/启动窗口豁免；watchdog-yield impl run 的停滞指标（stalls=8、合计 837.1 秒）证明被打断时仍在活跃跑；两 run 被补写后均无 run_metrics 行（无 latency_max 字段）。
  - 调查评估：在 impl 车道两个 SPEC 的收尾/中段暴露。已核实事实：21:14 案产物已提交分支（aab45e481 21:14、merge a45efc362 21:17）零交付损失，23:08 案同（merge 36095b1eb 23:09）；sweep 只补 interrupted 不补指标行。根因：sweep 的「残留」判定把「转写者（旧 daemon）已死但 run 在途/刚收尾未落 result」与「真残留」同判——上窗 #浪费#2 建议的「停机/启动窗口前后数秒豁免」不足以覆盖本窗形态（62/22 分钟长跑在途被杀）。与存量关系：fix-distill-observation-gaps 与 move-distill-trigger-to-push 两 spec 已全勾待归档（治蒸馏器早死终态兜底与触发面迁移），本窗蒸馏链未复发空转（runs 统计无终态残留 0）；但 sweep 判据本身两个 spec 均未触及，属残余缺口（代码级实锤）。结论：同族复发、判据缺口明确，值得在归档收尾时顺带补跳。
  - 建议：sweep 补写前增补在途判据：run 派发记录或 worktree 活跃分支 mtime 新于停机时刻则改记 pending（待定）而非 interrupted，交由运行期清扫器（runtime terminal-state sweep，liveness.py:562）按进程存活二次裁决；可并入 fix-distill-observation-gaps 归档收尾或独立小 spec。

- **纯文本轮通胀连续第二窗命中且跨车道扩散，响应端仍未定义、检测 spec 滞留未归档**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：planner-judge 车道 run（add-escalation-chain-admin-arbiter 的 1793691083）178 轮中 111 轮纯文本（无工具调用的模型回复轮，占 62.4%）、planner-plan 同 spec run 125 轮中 65 轮（52.0%），双双越过离群阈值（轮数>100 且占比>50%）；与上窗 code-fix 命中（50.5%）合计，同一模型 glm-5.3-flash 已在 3 个车道命中，复发敞口为每窗多烧一轮演化复核注意力（上窗实测白跑一轮复核）。
  - 证据：数据摘要第 6 节初筛离群两行的 turns/text_turns 原始值；两 run 档案 run_metrics 的 model 字段均为 glm-5.3-flash；spec/changes/evo-refine-midflight-outlier-dims/（离群维度细化 spec）仍含 proposal/design/tasks/verification-report 全套（tasks.md 6 处勾选全完成）滞留活跃区未归档。
  - 调查评估：在 planner 双车道暴露，为该离群维度首报后的第二窗命中。已核实事实：阈值与占比按摘要原始值转引；检测 spec 全勾待归档、归档动作拖延是响应端未落的一部分。根因未定（模型输出行为漂移假说，该 spec 原文口径），token 面不可量化（该车道 run_metrics 的 input_tokens=0 计量缺失）。与存量关系：检测端已闭环（维度细化 spec 全勾），提案自述命中后「仅进自省摘要」零自动动作——上窗建议「连续 ≥2 窗同车道命中再做收敛试验」，本窗两处命中均为不同车道（planner-judge/planner-plan 首窗），按该规则属留痕；但命中面从 code-fix 单车道扩散为三车道同模型形态，叠加检测 spec 归档拖延，构成恶化。结论：响应端缺口已从「单车道等待观察」升级为「跨车道系统性形态」，归档收尾是当前最小可行动作。
  - 建议：推动滞留的 evo-refine-midflight-outlier-dims 归档收尾，并在此过程中落最小响应定义：同车道连续两窗命中即按 model 字段做模型版本对照与提示词收敛试验（planner 车道当前为首窗命中，下窗再命中即触发）；归档拖延本身列入自进化车道跟进清单。

## 2026-11-05

### 浪费
- **stale自愈重启再杀3个在飞run，planner与两impl约113分钟作废（恶化）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：窗口内一次 stale_code_selfheal（daemon 检测磁盘代码比进程内存旧后自动计划重启的自愈链）计划重启经 50 秒排水窗口未能等到任何在飞 run 收尾，SIGTERM 硬杀 3 个在飞 run：planner-plan-add-systemd-hosting-1793755316-a1（40.1 分钟/111 轮出题全废）、impl-add-systemd-hosting-1793755316-a1（40.0 分钟）、impl-fix-escalation-chain-ledger-closure-1793755758-a1（32.7 分钟），合计约 113 分钟在飞时间作废并全数重派；交付零损失（分支保全、重派 45 秒至 23 分钟收尾），损失面为在飞工时加重派成本。
  - 证据：日志链：本地 10:00 fix-escalation impl 收尾提交 1b3a9904e 动 core/ → 09:24 已有 stale 检测 WARNING（磁盘 mtime 超 baseline）→ 10:01:13「Shutting down...」→ 10:02:06「Drain finished after 50s, remaining runs:[3个]」同秒三条「Sent SIGTERM to running agent」；planner run 档案尾部依次为 interrupted（reason=daemon shutdown，10:02:06.475）、run_metrics（duration_s=2403.5、turns=111、latency_max=493.3）、error「Exit code: 143」（exit 143 成批同刻出现=排水屠杀签名，见 error-attribution-denoise 能力页判读法）；两个 impl run 档案尾部仅 interrupted、均无 run_metrics 行（转写者随杀而死的指标盲区，与上窗同型）。
  - 调查评估：在 add-systemd-hosting 与 fix-escalation-chain-ledger-closure 两 spec 的 impl/planner 车道暴露。已核实事实：三个 run 的起止 span（09:22/09:29 起跑至 10:02 被杀）与 SIGTERM 行逐一度核，排水窗口 50 秒与上窗实测一致，对单轮 API 往返常态 60-490 秒的 run 结构性不够等。根因：结构性缺口——每个交付日动 core/ 的 merge 都触发 stale 自愈重启，重启必然撞上下一批在飞 run。与存量关系：这是 2026-11-04#浪费#2（上窗 4 次重启杀 6 个 run 约 114 分钟）的同族复发，其建议（排水窗口对齐 LLM 轮长、在飞 WIP checkpoint 续做、worktree 唯一性）至今未立项，spec/changes/ 无对应 spec；本例触发重启的收尾提交恰出自 fix-escalation-chain-ledger-closure spec 自身，交付税自食。结论：第二日连发证实敞口稳定，属系统性缺口非一次性失误。
  - 建议：将上窗建议立项小 spec：agents.run_drain_max_seconds 提到 ≥300 秒；drain 期间对在飞 run 落 WIP checkpoint 后即停、新进程按 checkpoint 续做而非整体重派；重启触发条件增加「在飞 run 数大于 0 时顺延重启」的最小闸门。

- **API停滞回落至20 run合计175.5分钟，升级信号面首次捕获并闭环（好转）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 20 个 run 累计 API 停滞（单轮 API 往返超 60 秒的等待段）10529.2 秒约 175.5 分钟，较上窗 370 分钟回落过半，仍为两窗前 92 分钟的近 2 倍；最重单 run planner-plan-add-systemd-hosting-1793757731-a1 停滞 1627.3 秒、最长单轮 387.5 秒；零失败零金额损失，损失面全在墙钟。
  - 证据：数据摘要第 6 节 20 行 api-stall 聚合行相加得 10529.2 秒（终态指标行无 total 字段，按聚合行口径转引并如实标注，与上窗同口径）；抽 planner-plan-add-systemd-hosting-1793755316-a1 终态 run_metrics 原始值核对吻合（latency_rounds=52、latency_stalls=9、latency_max=493.3）；本窗 admin 信号面首次出现 api_round_stall_escalated（API 停滞升级信号）：告警 a14031730875 于本地 10:02:11 落账（latency_max=493s）、10:12:08 处置终态 resolved 并回写 handled=true。
  - 调查评估：在 planner-plan×5、impl×4、spec-review×4、planner-judge×3 等多车道暴露。已核实事实：合计按聚合行口径相加、抽样与终态指标行吻合；升级信号面在本窗真实工作——唯一超 300 秒升级线的 run（493.3 秒）恰为被排水屠杀的非 success 终态，不被 success 豁免面（曾停滞但正常完成的 run 不升级，monitor-escalated-signal-negative-controls 的有意设计）覆盖，信号落账并闭环处置，回答了上窗「接线经陈旧自愈重启后是否真实生效」的遗留问题：生效。根因仍多假说并存（网关排队/长上下文/本地网络，2026-11-02-evo-add-api-stall-disposition-closeout 留痕），不预设。与存量关系：上窗建议「不再以升级信号为验证锚，改在 cost-observability（成本观测域）为停滞聚合定义常规出口（model 字段对照/收敛试验）」未落地——该域无新增能力页，spec/changes/ 无对应 spec。结论：三窗走势 92→370→175.5 分钟属持续摩擦非失控，观测闭环、聚合出口缺口。
  - 建议：按上窗建议落最小出口：连续两窗合计超 150 分钟时按 run_metrics 的 model 字段做模型版本对照与提示词/provider 路由收敛试验（本窗 20 run 的 model 字段已齐备可支撑），替代逐窗人工对账。

### 失误
- **task_gate拒收第二例：done_ids漏勾任务4.2，收尾自检仍缺席（恶化）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：fix-escalation-chain-ledger-closure 的实现重派 run 在终点被 task_gate（implementer 产物硬门）拒收：done_ids（TaskUpdate 完成记录）未覆盖已勾选任务 4.2，重派 a2 花 45.3 秒、12 事件补账过闸；损失约一次拒收-重派周期（分钟级），交付未损（merge 41940d213 已含全部任务提交）。
  - 证据：impl-fix-escalation-chain-ledger-closure-1793757732-a1 档案末行 gate-blocked（本地 10:06:35）reason=task_gate，error 原文「[task-gate] exit 0 但已完成任务与 TaskUpdate 记录不一致（implementer 产物硬门）: done_ids 未覆盖已勾选任务 4.2」；a2 档案 12 事件、duration 45.3 秒 result 收尾；与上窗同型：2026-11-03#失误#1 记 move-distill-trigger-to-push 首派 2895.5 秒被拒（漏任务 2.3）。
  - 调查评估：在 fix-escalation-chain-ledger-closure 实现收尾时暴露，且本例 a1 是 10:02 重启排水屠杀后的重派 run（09:29 起跑 32.7 分钟被杀→重派→收尾失配被拒），杀-重派-拒收链放大了重启税。已核实事实：拒收行与 a2 补账时长逐一度核。根因与上窗一致：run 内收尾自检不覆盖「tasks.md 勾选集合与 TaskUpdate done_ids 集合」对账，失配只能靠框架硬门终点拦截，agent 自述自检通过与硬门口径脱节。与存量关系：2026-11-03#失误#1 的第二例，其建议（收尾自检补两项对账）未落地即复发；守卫面两例均按设计工作、零漏网。结论：两窗两例构成执行惯性点，属 implementer 提示词自检清单缺口非框架缺口。
  - 建议：在 implementer 提示词收尾自检清单补两项：tasks.md 勾选集合与 TaskUpdate done_ids 集合一致、quality-gates.json 状态值在 passed 枚举内；落地后此类失配应在 run 内自纠而非终点拒收重派。

### 可改进
- **纯文本轮通胀第三窗命中且同车道三run并发，响应端仍未落地（恶化）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：planner-plan（出题）车道同窗 3 个 run 命中纯文本轮离群维度（turns>100 且纯文本轮占比>50%）：add-systemd-hosting 两派 58/111（52.3%）与 88/169（52.1%）、fix-escalation-chain-ledger-closure 一派 59/108（54.6%），合计 388 轮中 205 轮无工具调用；该形态第三窗持续命中且首次同车道多 run 并发，复发敞口为每窗多烧一轮演化复核注意力（上窗实测曾白跑一轮复核）。
  - 证据：数据摘要第 6 节三行初筛离群 run 原始值；三 run 终态 run_metrics 的 model 字段均为 glm-5.3-flash（其中 1793755316-a1 的 metrics 原文逐字段核对吻合）；检测 spec evo-refine-midflight-outlier-dims 已归档（提交 0c17b596f，11-04 08:44），其 proposal 三项交付均为观测端（text_turns 维度、取数修正、model 字段落行），响应端零定义。
  - 调查评估：在 planner-plan 车道暴露，为该维度第三窗命中且首次同车道聚集。已核实事实：三 run 占比与 model 字段逐一度核，检测 spec 归档件无响应端交付。根因未定（模型输出行为漂移假说，spec 原文口径），token 面不可量化（该车道 input_tokens=0 计量缺失）。与存量关系：上窗建议「同车道连续两窗命中即按 model 字段做模型版本对照与提示词收敛试验」——planner-plan 上窗首窗命中、本窗再命中 3 run，触发条件已达成，但响应端无机制承接（cost-observability 域无聚合出口能力页、无对应 spec）。结论：命中从跨车道扩散转为同车道聚集，收敛试验触发条件已满足，属观测闭环后响应端的最小落地时机。
  - 建议：落最小响应机制：同车道连续两窗命中即按 model 字段出对照报告并做 planner 提示词收敛试验（如压缩逐轮叙述性输出指引），单窗命中仅留痕；可挂靠 cost-observability 域新增能力页。

- **主树untracked散件探测逐分钟全量刷日志670条约1.7MB（新增）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：主树 untracked 散件归因探测（worktree-vc 周期盘点，将主树未跟踪文件归因到在用会话后复位宽限计时的只读探测）以每分钟一次的频率全量打印 53 个文件路径，窗口内 670 条 INFO 行（单条约 2.5KB，合计约 1.7MB 日志）；集合构成整天不变（.verify-fixture-sdh/ 验证夹具残留、spec/knowledge/_inbox 三件、idea.md 等）仍逐分钟重刷，属日志膨胀与检索噪音，零 run 损耗。
  - 证据：grep「主树 untracked 散件归因」全日志 1121 条（2026-10-30 起），其中 2026-11-04 当日 670 条，窗口末条 16:03:59Z（本地 11-05 00:03）；样例行每分钟一条、全量列出 53 个文件路径并以「复位宽限计时（不升级不处置）」收尾；集合中 .verify-fixture-sdh/ 为 add-systemd-hosting 验证夹具残留（git status 至今 untracked 未清理）。
  - 调查评估：在 worktree-vc 主树 WIP 盘点车道暴露。已核实事实：条数、每分钟频次、单条体积与集合构成逐一度核；行为语义本身正确（归因到主树活交互会话、非无主盲区、不升级不处置），缺的只是输出聚合——同集合指纹未变时逐分钟重复全量打印。与存量关系：worktree-vc 域「主树 WIP 占用归因单源、周期盘点与滞留升级」能力页已入库，覆盖归因与升级语义但未见日志聚合契约；spec/changes/evo-merge-back-wip-overlap-gate 带 SUPERSEDED.md（已被取代）非承接方。结论：纯日志卫生问题，量级随夹具滞留天数线性放大，适合小改随其他 worktree-vc 交付顺带落地。
  - 建议：探测输出按集合指纹聚合：集合不变时首次全量、其后降为一行计数摘要或每 N 分钟才重打；同时清理验证夹具目录或纳入 .gitignore 使集合收敛。

## 2026-11-06

### 浪费
- **mobile出题并行链三派两空转，串行第三派兜底落盘**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：redesign-dashboard-v2-ui-mobile 一份场景集耗三派出题才落盘：首派出题 run 整体报废（22 分钟 119 轮死于网关连接复位 ECONNRESET）、第二派被编排层超时取消（35 分钟 129 轮），三 run 合计纯 API 停滞约 58.6 分钟，出题链从 18:14 拖到 19:57，交付零损。
  - 证据：出题 a1 档案（planner-plan-redesign-dashboard-v2-ui-mobile-1793873658-a1.jsonl）末行 error「Exit code: 1」、result 行原文「API Error: Connection dropped (ECONNRESET)」、run_metrics（run 档案末尾终态指标行）turns=119/duration_s=1316.6/latency_stalls=4/max=258.1；a2 档案 cancelled 行 reason=「并行出题等待超时，取消后转串行重出」、turns=129/stalls=13/max=338.3（18:36:32 起跑，19:11:39 取消）；串行 a3（1793877098）turns=239 success、stalls=9/max=233.7；升级链三行日志：19:12「api_round_stall_escalated 信号已落」（告警 146abcebcdad，API 停滞升级信号）→ 19:17 invoking Administrator（run admin-fenix-harness-1793877431）→ 19:21 处置终态 resolved+handled=true。
  - 调查评估：在 mobile spec 场景出题车道暴露。已核实事实：a1/a2/a3 起止 span、终态行、停滞指标逐一度核吻合（档案 run_metrics 原值，三 run 停滞合计 577.0+1501.9+1439.1=3518 秒）；a2 的 35 分钟里停滞占 25 分钟，并行等待预算被 provider 长尾吃穿后触发取消，串行重出 45 分钟一次成功。根因分层：a1 死于网关连接复位（瞬态，错误文本自证形态）；a2 取消属编排层「并行出题等待超时→转串行」设计行为，但预算计时未区分「API 停滞等待」与「有效出题进展」，把 provider 长尾计入预算提前判死；停滞根因未定、多假说并存（网关排队/长上下文/本地网络，2026-11-02-evo-add-api-stall-disposition-closeout 留痕口径），不预设。与存量关系：Administrator 处置已定性「非产品缺陷、零干预收尾，338s 属 provider 长尾（与历史基线 514.3s 同量级）」（admin_disposition-admin-fenix-harness-1793877431.json 自述）；升级信号面第二次真实闭环（上窗告警 a14031730875 首例）；另注：取消事件的告警 kind 文案写作「人工取消 run」（告警 ff56c13408d7），实为编排层自动取消，处置记录特意澄清，命名易误导后续 triage。结论：串行兜底有效、交付零损，实损为两派空转轮次与约 58.6 分钟停滞等待；同窗该 spec 出题首判 17/30 场景 test-defect（其中 11 个败于夹具项目被用户级 registry 软删除，judge 补 fixture-registry-unignore seed 幂等解除后自愈）进一步拉长了验证链总时长。
  - 建议：并行出题等待预算改为停滞感知：run 处于 API 停滞区间（单轮往返超 60 秒）时预算暂停计时，避免把 provider 长尾误判为出题超时而取消重派；编排层自动取消的告警 kind 与「人工取消」文案区分开。

- **API停滞第4窗23run合计210分钟，聚合出口仍未落地（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 23 个 run 累计 API 停滞（单轮 API 往返超 60 秒的等待段）约 12607.5 秒 ≈ 210.1 分钟纯墙钟等待，为四窗序列 92→370→175.5→210.1 的第二高位；两窗合计 385.6 分钟已越过上窗自定的「连续两窗超 150 分钟做模型对照与收敛试验」触发线且无机制承接；零失败零金额损失。
  - 证据：数据摘要第 6 节 23 行 api-stall 聚合行相加得 12607.5 秒（终态指标行无 total 字段，按聚合行口径转引并如实标注，与前三窗同口径）；抽 6 个档案终态 run_metrics 原值核对吻合：a2 stalls=13/max=338.3、a3 stalls=9/max=233.7、evo-1793877486 max=350.2、planner-judge-mobile-1793880022 stalls=5/max=266.8、impl-v2ui stalls=5/max=187.2、code-fix-1793879016 stalls=13/max=151.9；单轮超 300 秒升级线 4 run——evo-1793877486（350.2，success）、planner-plan-v2ui-1793864343（325.5，success）、planner-plan-v2ui-1793868644（315.1，success）、a2（338.3，cancelled，唯一被升级面捕获）。
  - 调查评估：在出题/评审/实现/code-fix/evo 六车道普遍暴露。已核实事实：合计按聚合行口径相加、抽 6 档案原值吻合；上窗 175.5 分钟为其回顾留痕值（同口径，抽上窗档案 planner-plan-add-systemd-hosting-1793757731-a1 复核 stalls=9/max=387.5 与留痕吻合）。升级信号面本窗再次真实工作：唯一非 success 终态的超线 run（a2）触发 api_round_stall_escalated（告警 146abcebcdad，19:12 落账、19:21 处置闭环），3 个 success 终态超线 run 被 success 豁免面放行（monitor-escalated-signal-negative-controls 修复的有意设计）。根因未定、多假说并存（网关排队/长上下文/本地网络，既有留痕），不预设。与存量关系：cost-observability 域 api-stall-observability 能力页现行文本仍无聚合出口（grep 出口/收敛/对照零命中，本窗复核）；上窗建议的触发条件（两窗合计超 150 分钟）自上窗起成立、至今两窗无承接。结论：观测闭环、升级面工作、聚合出口缺口第四窗，属既有建议的落地拖延非新缺口。
  - 建议：落 cost-observability 域聚合出口：按 run_metrics 的 model 字段出模型版本对照报告并做提示词/provider 路由收敛试验（本窗 23 run 的 model 字段全部为 glm-5.3-flash、字段齐备），替代逐窗人工对账。

### 失误
- **quality-gates.json再现形态漂移，list冒充对象被放行**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：redesign-dashboard-v2-ui-mobile 实现收尾把 quality-gates.json（验证质量门状态文件）顶层 gates 写成 list（应为对象），守卫宽松对账告警放行、本窗零拒收零重派；这是该文件形态漂移第三窗第三种形状（11-03 枚举漂移「pass」、本窗结构漂移「list」），复发敞口为下次漂移撞上严格门时重演终点拒收-重派周期（11-03 实测代价 48 分钟 run 被拒）。
  - 证据：告警 4050a28333ff 与 17940053dbf9（quality-gates 形态漂移信号，本窗 18:56 恰为 impl-mobile 合并分钟）原文「quality-gates.json 顶层 gates 键非对象（实际类型 list，宽松对账，仅告警放行）: .fenix/verify-progress/redesign-dashboard-v2-ui-mobile」；本窗日志 grep「gate-blocked」「task_gate」零命中（守卫零拒收）。
  - 调查评估：在 mobile spec 实现收尾时暴露。已核实事实：两条告警同分钟成对、对象路径指向 mobile 的 verify-progress 目录、本窗无任何 gate-blocked。根因：quality-gates.json 由实现 run 自由写盘、写侧无 schema 校验，漂移只能靠 monitor 事后对账发现；monitor 按「宽松对账、仅告警放行」设计放行，执行层得不到硬反馈，漂移惯性得以延续。与存量关系：2026-11-03#失误#1（pass/passed 枚举漂移致 48 分钟 run 被拒）与 2026-11-05#失误#1（task_gate 的 done_ids 失配第二例）同族，两例建议（implementer 收尾自检清单补对账与枚举校验）至今未落地（core/ 内 grep「收尾自检」无提示词面命中，实现提示词模板落点未核实）；本窗新增第三种漂移形状（list 冒充对象），证实漂移面在枚举维之外还有结构维。结论：守卫面按设计工作（发现+放行+留痕），缺口在写侧自检缺席，属执行惯性点非框架缺陷，两例历史建议应合并落地。
  - 建议：为 quality-gates.json 落共享写侧校验（顶层 gates 必须对象、status 枚举限 passed），并把该文件写后自检并入 implementer 收尾自检清单（与 tasks.md 勾选↔TaskUpdate done_ids 对账项同批），使形态漂移在 run 内自纠而非告警留痕。

### 可改进
- **晋升lint不识在途依赖，mobile晋升延迟44分钟**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：redesign-dashboard-v2-ui-mobile（depends_on redesign-dashboard-v2-ui）起草晋升连续两次被产物晋升声明检查（promotion lint）拒绝，卡 drafted（草案）态 44 分钟，靠 30 分钟恢复节拍在基线 spec 合入后才自动晋升；同族前例（10-31）曾因同 lint 双失败触发 daemon_errors critical 误升级人工面并建议重启 daemon。
  - 证据：日志链：08:22:43Z 与 08:36:47Z 两条「Promotion lint failed 'redesign-dashboard-v2-ui-mobile'」ERROR（7 个 modify 声明路径——v2/theme.tsx、overview.tsx、projectDetail.tsx、specDetail.tsx、settings.tsx、help.tsx、ops.tsx——全不在主树）；08:36:47Z 与 09:06:48Z 两条「Recovery: re-triggering promote」（event_bus 恢复节拍）；09:06:48Z「Auto-promoting … drafted → reviewing」（本地 17:06:48，恰为 spec-review 起跑同一秒）；基线 v2-ui 实现分支合入主树为提交 05fa47338（16:50）；前例：fenix-harness.log 2026-10-31T12:33/12:34 同 lint 对 add-arbiter-backlog-sweep 双失败后，admin_monitor 以「同指纹 ≥2 次且最近两次间隔 ≤5 分钟」升级 daemon_errors critical（信号原文在档）。
  - 调查评估：在 mobile spec 起草晋升时暴露。已核实事实：双失败、两次恢复节拍 re-trigger、晋升成功时刻（17:06:48）与基线合入时刻（16:50）的先后关系逐一度核；mobile spec 对 7 个 v2 文件声明 modify 语义正确（移动端适配就是改这些文件），错不在声明而在时序——晋升发生在基线实现分支合入前 28 分钟，lint 的「modify 路径必须在主树存在」判据结构性地不兼容 depends_on 在途基线。根因属系统性缺口：晋升链现有「软化不可满足声明」步骤未覆盖「路径将由在途依赖交付」形态（spec-lifecycle 域 draft-promotion-gate 能力页现行规则无 depends_on 豁免，本窗复核），属既有规则的缺口而非重复立项。与存量关系：10-31 同 lint 双失败曾把声明类 lint 失败当 daemon 故障判读、误升级 critical 并建议重启 daemon；本窗双失败间隔 14 分钟侥幸未触发同指纹升级线，敞口仍在。结论：恢复节拍兜住了交付，代价 44 分钟管线延迟与 2 条 ERROR 噪音，值得小 spec 治本。
  - 建议：promotion lint 对「声明路径命中未合入 depends_on 基线 spec 自身 deliverables」的 modify 声明改记 existence-pending（放行加注解，或晋升触发顺延至依赖合入事件）；同步收紧 daemon_errors 指纹升级面对 pm_engine 声明类 lint 失败的判读，不再建议重启 daemon。

- **startup sweep同秒误标第三例，成功蒸馏档案裂两份（恶化）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：04:06 daemon 陈旧自愈重启（stale_code_selfheal，检测到磁盘代码比进程内存旧后计划重启的自愈链）时，启动清扫（startup terminal-state sweep，daemon 启动时对尾部无终态 run 档案补写 interrupted 的扫描）把同秒派发、且 19 分钟后成功落库的蒸馏 run 误补 interrupted——该 run 档案裂成两份（归档侧记失败、活跃侧记成功），账面失真但交付零损；同秒竞态第三日连发，前两例实损 62/22 分钟在飞 run。
  - 证据：归档件 runs/archive/knowledge-distiller-add-systemd-hosting-1793822801.jsonl 全文两行：started（rounds=0，04:06:41）+ interrupted（reason=startup terminal-state sweep，20:06:41.721Z）；活跃件 runs/knowledge-distiller-add-systemd-hosting-1793822801.jsonl 三行：heartbeat 04:21:41 → round 04:25:05 → result 04:25:06（commit 9d5f616b9）；日志行「Startup terminal-state sweep: 补写 1 个遗留 无终态 run 的 interrupted 终态: knowledge-distiller-add-systemd-hosting-1793822801」（20:06:41.721467Z）；蒸馏产物经 git show 9d5f616b9 实锤（daemon-runtime/systemd-hosting.md 等 14 个知识文件）。
  - 调查评估：在蒸馏车道（knowledge-distill，归档件知识蒸馏）消费 add-systemd-hosting、daemon 陈旧自愈重启窗口内暴露。已核实事实：两份档案逐行核对、误标 interrupted 与成功产物共存于同 id 的两个文件、重启链闭合（03:10 stale 检测 WARNING → 04:06 空闲 301 秒触发重启 → 启动清扫同秒补写 → 恢复重派 19 分钟后成功）。根因：run-resilience 域 runtime-run-sweep 能力页明文「启动清扫既有行为（孤儿进程存活不阻塞补写）保持不变」——启动清扫只看「尾部无终态」不做在途判据，与恢复重派同秒竞态结构性无解；本例新形态是账面失真升级为档案分裂（归档侧 interrupted 与活跃侧 result 各执一词），对账时需人工拼合。与存量关系：2026-11-04#可改进#1 的第三例复发，其建议（补写前对派发记录或档案 mtime 新于停机时刻的 run 改记 pending）仍未落地；fix-distill-observation-gaps 与 move-distill-trigger-to-push 至今滞留 spec/changes/ 活跃区且均未触及 sweep 判据（11-04 代码级结论，本窗未见反证）。结论：本例零实损但证实敞口稳定（三窗三例），判据缺口仍开放，与 2026-11-04#可改进#1 同源不另立项。
  - 建议：同 2026-11-04#可改进#1：启动清扫补写前增补在途判据（派发记录或档案 mtime 新于停机时刻→改记 pending 交运行期清扫二次裁决），并补一步对账自愈——同 id 档案活跃侧已出现新终态时撤回误补的 interrupted。

- **纯文本轮通胀第4窗命中，出题车道3连窗响应仍缺席（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：planner-plan（出题）车道本窗 2 个 run 命中纯文本轮离群维（text_turns，无工具调用的模型回复轮：a1 61/119 占 51.3%、a2 70/129 占 54.3%），该形态第四窗持续命中、出题车道第三连窗（11-04 一 run、11-05 三 run、本窗两 run，同一模型 glm-5.3-flash）；复发敞口为每窗多烧一轮演化复核注意力，上窗实测曾白跑一轮复核。
  - 证据：两 run 档案终态 run_metrics 原值：a1 turns=119/text_turns=61/duration_s=1316.6、a2 turns=129/text_turns=70/duration_s=2106.6，model 均为 glm-5.3-flash（逐字段核对吻合）；检测 spec evo-refine-midflight-outlier-dims 已归档（spec/archive/2026-11-04-evo-refine-midflight-outlier-dims 在档实证），其三项交付均为观测端、无响应端定义。
  - 调查评估：在 mobile spec 出题车道暴露，为该离群维度第四窗命中。已核实事实：占比与 model 字段逐一度核，检测 spec 归档件无响应端交付。根因未定（模型输出行为漂移假说，检测 spec 原文口径），token 面不可量化（该车道 run_metrics 的 input_tokens=0 计量缺失）。与存量关系：上窗条目 2026-11-05#可改进#2 建议的「同车道连续两窗命中即按 model 字段做模型对照与提示词收敛试验」——出题车道 11-05 窗（3 run）与本窗（2 run）已两连窗命中，触发条件成立满两窗，响应端仍零机制（cost-observability 域无聚合出口能力页、spec/changes/ 无对应 spec，本窗复核）。结论：从「跨车道扩散」到「同车道聚集」再到「同车道连窗」，观测闭环后响应端落地时机已过两窗，建议不再观察直接落最小响应。
  - 建议：落最小响应机制：同车道连续两窗命中即按 model 字段出对照报告并做出题提示词收敛试验（如压缩逐轮叙述性输出指引），单窗命中仅留痕；可与 API 停滞聚合出口同一个小 spec 承接（同域 cost-observability、同数据源 run_metrics）。

- **distill重试台账成功不清账，欠账告警落库后复燃**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：add-systemd-hosting 的知识蒸馏已于 04:25 落库（提交 9d5f616b9），但「knowledge-distill 重试台账欠账超 24 小时未重试」告警在其后 17 与 20 小时仍复燃两次（21:30、次日 00:00），台账成功不清账将持续空转 warning 噪音，并误导「蒸馏仍未完成」的人工判读。
  - 证据：告警 7c529c2bdcfc（21:30）与 4834d132796d（次日 00:00）原文均为「knowledge-distill 重试台账欠账超 24 小时未重试（1 条）：add-systemd-hosting（登记 2026-11-04）」；蒸馏成功实锤：runs/knowledge-distiller-add-systemd-hosting-1793822801.jsonl result 行 commit=9d5f616b9（04:25:06），git show 该提交含 systemd-hosting.md 等 14 个知识文件；窗内该告警共 4 次（00:02/04:11 两次属落库前合法欠账提醒，21:30/00:00 两次为落库后复燃）。
  - 调查评估：在蒸馏重试台账的消费面暴露。已核实事实：4 次告警时刻与落库时刻（04:25）先后核对，后两次分别晚于落库 17/20 小时，且告警语义仍是「未重试」而实际重试已成功。根因：重试台账条目仅在人工核查或显式处置时清账，蒸馏成功路径（result 行带 commit）不回写台账，欠账检查只看登记时间不看完成状态。与存量关系：2026-11-04#知识真相源#1 预测「将由 daemon 重启续跑接管」已应验（04:06 重启→按台账恢复重派→成功），该待办可判闭环（见 resolved）；但配套告警面未同步，台账成功清账缺口此前无条目登记，属本窗新发现。结论：纯记账卫生问题、量级小（warning 级、约 8 小时一拍），但持续污染「蒸馏是否完成」的判读信号，适合随蒸馏车道下次交付顺带落地。
  - 建议：蒸馏 result 行落 commit 后同步清账（或欠账检查先核对该 spec 是否已有 distill 提交再告警），告警文案带上最近一次尝试状态防误判。

- **主树untracked探测刷屏862条，聚合改造未落地（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：主树 untracked 散件归因探测（worktree-vc 周期盘点，将主树未跟踪文件归因到在用会话后复位宽限计时的只读探测）本窗按每分钟一次全量打印 862 条 INFO 行（上窗 670 条，+29%），从 00:01 持续刷到 22:10，约 2MB 日志膨胀与检索噪音；集合构成已从 53 文件收敛到 5 文件，但逐分钟重刷行为未变。
  - 证据：窗口内 grep「主树 untracked 散件归因」862 条（日志扫描计数，UTC 2026-11-04T16:01 ~ 2026-11-05T16:01）；样例行全量列出 5 路径（docs/superpowers/specs/2026-10-28-agent-card-redesign-design.md、idea.md、spec/knowledge/domains/worktree-vc/stray-escalation-clock-persistence.md、同目录 untracked-stray-session-attribution.md、z-ignore-control-probe-file）并以「复位宽限计时（不升级不处置）」收尾；相关告警 b981cdd296c4/eca93b38939a（untracked 首现提示）与 fcf24fe41ff9（超阈值滞留，info 只告警）在档。
  - 调查评估：在 worktree-vc 主树 WIP 盘点车道暴露，为 2026-11-05#可改进#3 的第二窗复发且量升。已核实事实：条数、每分钟节奏、集合构成收敛（53→5，大头随 knowledge fold 提交入库）逐一度核；行为语义仍正确（归因活会话、非无主盲区、不升级不处置）。根因不变：缺输出聚合契约——同集合指纹未变时逐分钟全量重打。与存量关系：上窗建议（按集合指纹聚合：首次全量、其后一行计数摘要或 N 分钟降频）未落地；本窗集合里恰有该能力域自家两页知识页（untracked-stray-session-attribution、stray-escalation-clock-persistence）滞留未跟踪——蒸馏产物本身成为刷屏素材。结论：纯日志卫生问题，量级随散件滞留天数线性放大，聚合改造拖延一窗、持续恶化。
  - 建议：维持上窗建议：探测输出按集合指纹聚合（集合不变时首次全量、其后降为计数摘要或降频重打）；顺带把滞留的两页 worktree-vc 知识页与 idea.md 等散件收编提交使集合收敛。

## 2026-11-07

### 知识真相源
- audit 语义项转写失败：contradiction（spec/knowledge/domains/worktree-vc/mergeback-archive-residue-selfheal.md × spec/knowledge/domains/worktree-vc/wip-defer-merge-retry.md），请人工核查
- audit 语义项转写失败：contradiction（spec/knowledge/domains/dashboard-frontend/v2-overview-page.md × spec/knowledge/domains/dashboard-frontend/v2-project-detail-page.md），请人工核查
- audit 语义项转写失败：contradiction（spec/knowledge/domains/dashboard-frontend/unified-page-title-bar.md × spec/knowledge/domains/harness-integration/agent-harness-adapter.md），请人工核查

## 2026-11-08

### 可改进
- **[arbiter:add-inte] 集成测试交付物代理注入面缺失（GitHub 限速环境下「修环境」出口不可达）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：add-integration-test-env 及同类 Docker 克隆型 SPEC 的验证轮在国际链路限速时段必败，manual_fixed_reverify（修环境重验）出口结构性不可达，人工只剩「豁免（失覆盖面）」或「赌网络窗口重验」两选项；每次限速窗口都产生一轮豁免握手停车+人工裁决负担
  - 证据：tests/integration/run.sh 与 Dockerfile 不支持代理环境变量注入/透传（无 HTTPS_PROXY 类面）：验证轮容器内 GitHub bulk 截断时唯一失败路径无法通过环境修复翻绿（.fenix/runs/archive/admin-add-integration-test-env-1794066458.jsonl 探针：~41KB/s、8m47s 死亡、ref 协商与 npm 健康；.history/it-verify/smoke/orchestrate.log:5,11 GnuTLS -110/early EOF）；同轮证明交付物经 FENIX_IT_GIT_REPO 本地源路径实测全绿（.fenix/verify-evidence/add-integration-test-env/smoke-summary.json）；触发 run_id=arbiter-add-integration-test-env-1794067782（签名 add-integration-test-env::inconclusive_loop，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 inconclusive_loop（spec=add-integration-test-env）：'add-integration-test-env' 连续 1 轮验证失败均被裁决归类 env（级二豁免握手首次命中即升级（judge 已裁决全 env），env 断言 2 条、blocked-env 场景 0 个），judge 已裁决全部失败归环境、等待人工豁免或修环境——自动重验已停止。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：交付物增强：run.sh 支持 FENIX_IT_HTTPS_PROXY（或透传宿主 HTTPS_PROXY/ALL_PROXY）并配置容器内 git/npm 走代理；或克隆源分级 fallback（GitHub → 镜像源 → 本地源）；契约语义边界（公开克隆契约在代理/镜像源下是否仍算覆盖）需 owner 拍板后成文

- **[arbiter:add-inte] 验证轮对网络面瞬态劣化无探针延迟重验自愈（env 失败直接烧轮进豁免握手停车）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：瞬态网络劣化把「等几小时自然恢复后重验」变成人工裁决+整轮验证预算消耗（本轮 impl 修复轮 $29 + admin run $4.2 + 验证轮与 arbiter 轮成本）；豁免握手停车频次被网络波动放大；限速窗口内立即重验还可能再烧一轮
  - 证据：验证轮 2026-11-07T15:43Z GitHub bulk 截断判 env 进豁免握手停车（.fenix/verify-progress/add-integration-test-env/judge_attribution.json + .fenix-run-result.json）；约 8.5 小时后宿主 bulk 面自然恢复（Arbiter 探针 run arbiter-add-integration-test-env-1794067782：浅克隆 44s/116MB RC=0）；现行重验前补救探针仅覆盖 dist 新鲜度面（verdict-env-exemption-handshake「重验前补救」段），无网络面探针与延迟重验窗；触发 run_id=arbiter-add-integration-test-env-1794067782（签名 add-integration-test-env::inconclusive_loop，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 inconclusive_loop（spec=add-integration-test-env）：'add-integration-test-env' 连续 1 轮验证失败均被裁决归类 env（级二豁免握手首次命中即升级（judge 已裁决全 env），env 断言 2 条、blocked-env 场景 0 个），judge 已裁决全部失败归环境、等待人工豁免或修环境——自动重验已停止。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：verify 引擎对 env 类（网络签名）失败引入带网络探针的延迟重验窗：T+N 小时后自动 probe（浅克隆探针通过才派重验，一次为限），与豁免握手衔接（自动重验成功则免人工裁决；失败再进既有停车）；需设计自动延迟重验与人工 choices 的优先级/互斥边界，避免与 grant_env_exemption 竞态

- **[arbiter:add-inte] inconclusive 升级停车缺调度守卫（MUST NOT enqueue 承诺仅由 30 分钟退避支撑）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：级二豁免握手/inconclusive 升级停车车道全部受影响：每次停车 30 分钟后验证轮自动重烧（预算+成本），若环境未恢复则再败再进握手+SIGNAL+Admin/Arbiter 链路重烧；「人工处置是唯一出路」的契约语义名存实亡，人工 choices 与在飞验证轮竞态（本例在飞轮结果将悬置于人工拍板之前）
  - 证据：core/pm_engine/verification/escalation.py:251-360 _escalate_inconclusive_parking docstring 承诺「升级后停止自动重验（MUST NOT enqueue verifier）——人工处置是唯一出路」，实现仅写 _dispatch_backoff_until=now+30min（注释自认用途「防 orphaned_state 误报」）；grep 全 core：_in_inconclusive_reverify 旗标消费点仅在 verification 内部（judge 预算隔离），dispatch 面无停车守卫。实测：本 spec 退避 16:17:38Z 到期后 16:19:47Z auto 重派 verifier（.fenix/logs/fenix-harness.log:18933 channel=auto agent_type=verifier），与 Arbiter#1 escalate 挂靠（16:18:43Z）竞态，人工裁决窗口实测仅 30 分钟。触发 run_id=arbiter-add-integration-test-env-1794068323；触发 run_id=arbiter-add-integration-test-env-1794068323（签名 add-integration-test-env::inconclusive_loop，来源 escalation-alert）
  - 调查评估：触发信号 inconclusive_loop（spec=add-integration-test-env）：'add-integration-test-env' 连续 1 轮验证失败均被裁决归类 env（级二豁免握手首次命中即升级（judge 已裁决全 env），env 断言 2 条、blocked-env 场景 0 个），judge 已裁决全部失败归环境、等待人工豁免或修环境——自动重验已停止。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：调度器派发守卫：dispatch 面对带 INCONCLUSIVE_PARKING_ERROR_MARKER（或 _in_inconclusive_reverify=True 且无 admin 放行处置记录）的 spec 跳过 enqueue（错误文案已承载判据，标记常量已存在），仅 grant_env_exemption/manual_fixed_reverify/abandon 三 choice 动作或显式 unfreeze 可解除；同时保留 _dispatch_backoff_until 的 orphaned_state 防误报原职责

- **[arbiter:add-inte] 孤儿处置生效核查无因果归属校验（状态推进冒领为处置生效证据）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：孤儿处置收敛车道在「处置=升级移交（escalate/handoff）」形态下系统性假闭环风险：Administrator 环境核查通道 SIGNAL 被错误收口（人工三选一未发生），处置台账混入因果不符的 resolved 记录；人工 choices 告警虽仍 pending 未被吞，但 SIGNAL 收口后 AdminMonitor 不再对该 spec 做环境核查唤起，链路观感=已闭环
  - 证据：spec/knowledge/domains/admin-ops/admin-orphan-disposition-effect-check.md 设计为 fail-closed（「宁可滞留升级，不可假闭环」）且「只信外部真实状态证据」，但判据未校验状态推进与处置动作的因果归属。实测：Admin run 1794066458 处置为 escalate→handoff=arbiter（本不改 spec 状态），AdminMonitor 孤儿扫描却把调度器退避到期自然重派导致的「frozen=False status=testing」当作其生效证据，16:25:36Z 回填 resolved 并收口 Administrator 通道 SIGNAL ddaf28d7175c（.fenix/logs/fenix-harness.log:18967-18968，.fenix/admin_alerts.json#f08188b52aa9 evidence=『STATE frozen=False status=testing（已解冻推进）』）——与该 Admin 处置「等待人工豁免或修环境」语义相反的状态变化被采信。触发 run_id=arbiter-add-integration-test-env-1794068323；触发 run_id=arbiter-add-integration-test-env-1794068323（签名 add-integration-test-env::inconclusive_loop，来源 escalation-alert）
  - 调查评估：触发信号 inconclusive_loop（spec=add-integration-test-env）：'add-integration-test-env' 连续 1 轮验证失败均被裁决归类 env（级二豁免握手首次命中即升级（judge 已裁决全 env），env 断言 2 条、blocked-env 场景 0 个），judge 已裁决全部失败归环境、等待人工豁免或修环境——自动重验已停止。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：生效核查按处置动作形态分流判据：escalate/handoff 类处置的「生效」证据应为链上接续（Arbiter 接手记录/人工 choice 落账），而非 spec 状态推进；spec 状态推进类证据仅适用于「处置=状态动作（unfreeze/reset）」形态且需校验 Transition 的 trigger/channel 与处置动作语义一致（capability 页已有 channel/note 对账机制，收紧到逐形态匹配即可）

## 2026-11-09

### 知识真相源
- audit 语义项转写失败：duplicate（spec/knowledge/domains/knowledge-atlas/knowledge-anchor-discipline.md × spec/knowledge/domains/knowledge-atlas/knowledge-atlas-directory.md），请人工核查

## 2026-11-11

### 可改进
- **[arbiter:redesign] judge 生命周期硬上限进度感知**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：验证车道长修复链 spec（多轮 test-defect 修复 + product 修复）在接近真实收敛点时被计数冻结打断，每次冻结消耗一次 Arbiter/人工裁决成本（本 spec $40.6、judge 侧 ~18.6M input tokens）。
  - 证据：fail_history.json（第 6 轮 4 非过）→ 修复后 report.json（20/22）：6 次派发期间失败集单调收缩（18 过→20 过），冻结发生在修复刚闭环、残留失败首次真实执行的轮界；STATE _judge_rerun_count 生命周期累计不区分「有产出的修复推进」与「空转复判」。；触发 run_id=arbiter-redesign-chain-panel-ui-1794326450（签名 redesign-chain-panel-ui::judge_rerun_cap，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 judge_rerun_cap（spec=redesign-chain-panel-ui）：'redesign-chain-panel-ui' judge 重跑超上限（6/5 轮），已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：失败集严格改进（本轮失败/级联集为上轮真子集）时对 _judge_rerun_count 衰减或部分返还；或给「修复轮闭环后的首轮裁决」设一次豁免额度；或冻结告警附「失败集改进轨迹」辅助人工快速解冻决策。

- **[arbiter:redesign] fail_history cause_type 语义与裁决归因对齐**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：bug-found→impl 修复轮的派发依据与 judge 裁决语义存在偏差：修复面被放大到 4 场景（本轮 impl 自行复核纠偏未造成错误修复，但若 impl 不复核，可能对 flaky/级联场景做空修复）。
  - 证据：第 6 轮 judge 裁决（verification-report.md）：仅 1 个 product bug（BUG-01），bento 判 flaky、两队列场景判级联「非独立缺陷」；但机械 fail_history.json 将 4 个非过场景整体记为 cause_type=real-bugs/failure_class=product。；触发 run_id=arbiter-redesign-chain-panel-ui-1794326450（签名 redesign-chain-panel-ui::judge_rerun_cap，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 judge_rerun_cap（spec=redesign-chain-panel-ui）：'redesign-chain-panel-ui' judge 重跑超上限（6/5 轮），已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：fail_history 逐场景记录 judge 归因（仅 product 子集入 real-bugs），或将 failure_class 与裁决产物对齐（1 product + 3 flaky/cascade）。

- **[arbiter:redesign] 验证侧冻结告警引用报告的时点一致性**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：judge_rerun_cap 等验证侧冻结的 error 指向裁决报告时，该报告可能不含最终引擎轮现场，人工需自行发现 report.json 才能拿到最新失败明细，增加误判面。
  - 证据：STATE error 文案「详见 spec/changes/redesign-chain-panel-ui/verification-report.md」，该文件 mtime=本地 23:43（第 6 轮裁决、修复前 18/22 现场）；修复后轮引擎现场仅存于 report.json（16:00:50Z，20/22+残留失败明细）——人工按 error 指引读到滞后一轮的现场。；触发 run_id=arbiter-redesign-chain-panel-ui-1794326450（签名 redesign-chain-panel-ui::judge_rerun_cap，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 judge_rerun_cap（spec=redesign-chain-panel-ui）：'redesign-chain-panel-ui' judge 重跑超上限（6/5 轮），已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：冻结写点把最新 report.json 摘要/逐场景表附进告警 evidence，或 error 文案并列指出 report.json 路径。

- **[arbiter:redesign] arbiter escalate 后升级告警同签名复现入链即时烧配额**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：每次 Arbiter escalate 都会立即再烧一次复现配额（缺省 3 次/签名）做零变化复查：同签名最多浪费 2 轮完整 Arbiter run（墙钟约 30 分钟、成本约 4-5 USD 量级），结论必然与首次相同；告警零噪音分层被重复 run 稀释（人类看到的是重复升级而非新信息）。
  - 证据：fenix-harness.log 时序：16:15:20.735（attempt 1 产裁决包升级）→ 16:15:44.099（人工告警 e9cc3a192d65 创建，endpoint=arbiter-escalated）→ 16:15:44.345（「arbiter 触发入队（单飞串行）source=escalation-alert」）——arbiter-escalated 人工告警自身作为 escalation-alert 信号在 250ms 内复现入链，场景零变化即再派发 Arbiter；本 run（arbiter-redesign-chain-panel-ui-1794327344）即该复现 attempt 2 实例（attempt 1 耗时 869.9s / 2.16 USD 量级）；arbiter_ledger.jsonl chain-ev-1794327344345 与告警 created 同秒互证。；触发 run_id=arbiter-redesign-chain-panel-ui-1794327344（签名 redesign-chain-panel-ui::judge_rerun_cap，来源 escalation-alert）
  - 调查评估：触发信号 judge_rerun_cap（spec=redesign-chain-panel-ui）：'redesign-chain-panel-ui' judge 重跑超上限（6/5 轮），已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：复现入链去重面增加守卫：endpoint=arbiter-escalated 且告警 pending 未人工处置时不自动复派（或要求场景变化信号才复派，如新一轮 verify report / STATE 变更 / 告警内容更新）；或将 arbiter-escalated 产物告警改为终态人工包形态（不再作为链触发源）。方向供自进化立项裁量。

- **[arbiter:redesign] 冻结场景描述与实现传输通道漂移无守卫（alert-resolve ?project 措辞陈旧）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：影响验证裁决面：judge 定性轮、场景修复轮与人工裁决包读者都可能沿陈旧描述向错误方向归因（多烧修复预算或误判 product-bug）；场景描述自带「路径出处」锚点机制但不含传输形态类实现细节的新鲜度约束，漂移静默存在。
  - 证据：test_scenarios.json 中 w-queue-exec-ack-self-heal 描述声称「断言裁决请求打 /api/alert-resolve?project=rcp-chain-showcase」，但实现已收敛为 body 通道（dashboard.ts:675-682，code-review item 7045ef4ae4c7 收敛旧 ?project= 双通道；alert_routes.py:539-583 query 优先/body 兜底/缺项目 400）；官方轮捕获样例亦为裸 URL（含 body）。本次 Arbiter 复查中该措辞险些引导出一条假 product-bug 机制（前端丢参致服务端失配），经代码面核查方排除。；触发 run_id=arbiter-redesign-chain-panel-ui-1794332909（签名 redesign-chain-panel-ui::judge_rerun_cap，来源 startup）
  - 调查评估：触发信号 judge_rerun_cap（spec=redesign-chain-panel-ui）：'redesign-chain-panel-ui' judge 重跑超上限（6/5 轮），已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：候选方向：①场景描述 freshness 守卫——描述中出现的 URL/参数形态断言词与当前实现做静态比对（沿用既有「路径出处」锚点思路扩展到传输形态词），漂移即在 verify 预检或 repair 轮提示刷新；②端点传输通道类 code-review item（如 7045ef4ae4c7）落位时联动扫描引用该端点的冻结场景描述并触发描述刷新（复用场景修订处置出口）；③最低成本：在场景描述契约中把「请求形态措辞」降级为非断言性叙述，断言一律以 steps.network_assertions 单源为准，消除双源漂移面。

- **[arbiter:add-plat] 修复轮裁剪重验缺验证实例隔离（主树裸跑撞 merge-back 瞬态假失败）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：所有走 scenario-repaired 修复轮裁剪重验（及同缝的其他主树裸跑重验路径）的 SPEC：重验窗口与任意车道 merge-back/autostash 并发时，源码锚位类契约测试（inspect.getsource 按 co_firstlineno 切磁盘文件）确定性瞬态假失败——假失败驱动 judge 重跑，消耗生命周期累计硬上限预算，最终以 judge_rerun_cap 假冻结收场（本次即实例）。危害形态：预算被环境噪声烧穿、验证收敛被延迟、人工/arbiter 处置成本。
  - 证据：daemon 日志 18:07:26Z 重验启动无 worktree 创建行（judge#1-#5 轮均有 worktree 创建/清理日志对）；18:11:15.270-526Z code-fix-1794332918 车道对主树 Autostash→Merged→Stash popped 与 runner.py mtime 18:11:15.374Z 秒级吻合；report.json 中 full-regression 的 5 组 inspect.getsource 锚位断言摘录全部错位到相邻函数；主树稳态复跑 2 passed。两源（日志时序 + mtime/复跑）互证。；触发 run_id=arbiter-add-platform-abstraction-layer-1794334845（签名 add-platform-abstraction-layer::judge_rerun_cap，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 judge_rerun_cap（spec=add-platform-abstraction-layer）：'add-platform-abstraction-layer' judge 重跑超上限（6/5 轮），已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：①修复轮重验（scenario-repaired 重入执行路径）复用首轮验证的 worktree 隔离语义（与 judge run 同缝创建/清理）；②重验启动前探测主树 merge-back 在飞信号（worktree_manager merge 锁/日志边沿）短暂挂起；③全量回归类场景的源码锚位断言失败时自动做一次稳态复跑（如 sleep 后重测或对比 merge-base 状态）再定 fail。

- **[arbiter:add-plat] judge 生命周期累计硬上限与场景原地修复重入的结构性互掐（复裁派发注定撞墙）**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：探针债务集中型 SPEC（首轮大面积 test-defect）即使修复路径完全健康，也会在复裁步被硬上限假冻结，白名单③之外的自动化无法续走，每次都产生一轮 arbiter/人工处置成本；硬上限「防异常循环」的设计意图与「正常收敛耗尽」的真实形态混同。
  - 证据：本 spec 生命周期 5 次真实派发全为正常修复收敛（14→4→3→2→1，_scenario_repair_exhausted_rounds=0、拒收 0 轮）；judge#5 修复被采纳后重入的复裁派发是管线必经步骤（日志 18:06:55 采纳→18:07:26 重执行→18:20:45 [阶段3] 复裁），但生命周期累计 6>5 在派发门无条件拦截——即无论重执行结果如何，第 6 次派发必然撞墙冻结。冻结告警附的修复预算上下文（未耗尽）无法区分「异常重入循环」与「正常修复收敛的资源耗尽」。；触发 run_id=arbiter-add-platform-abstraction-layer-1794334845（签名 add-platform-abstraction-layer::judge_rerun_cap，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 judge_rerun_cap（spec=add-platform-abstraction-layer）：'add-platform-abstraction-layer' judge 重跑超上限（6/5 轮），已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：①scenario-repaired 重入的复裁派发改计入（spec, 验证轮）轮内计数（judge-rerun-governance 已有轮内阈值 2 先触发升级），不再烧生命周期累计预算；②硬上限派发门拦截前检查最近一轮裁决产物：若分类计数已收敛到 test-defect=0 且 product-bug=0（或仅剩已修复申报场景），放行最后一次复裁派发并告警留痕；③冻结告警 evidence 增加「最近一轮裁决收敛度」字段（上轮 vs 本轮失败数趋势），供裁决者直接判断是否正常收敛。

## 2026-11-12

### 浪费
- **stale悬空强制重启硬杀全仓审查run，106分钟作废覆盖延迟一天**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：一次全仓代码审查 run 跑了 106 分钟、694 轮后被排水硬杀，已完成 6/21 波（170/352 文件），剩余约 182 个文件的审查覆盖延迟约 22 小时才由续跑接管；这是本窗 6 次计划内重启中唯一一次杀到在飞 run（其余 5 次 drain 均为 0 秒空排水），交付零损失（已落盘分片保全）。
  - 证据：日志 17:47:29Z 告警 591f9f54784a（stale_code_dangling_timeout，陈旧悬空超时升级告警）自述「不再等待空闲、直接触发规划性重启」，17:47:31 Shutting down，17:48:24「Drain finished after 50s, remaining runs: ['code-review-1794326531']」同秒向该全仓周期审查 run 发 SIGTERM；其档案（.fenix/runs/archive/code-review-1794326531.jsonl）末三行依次为 interrupted(reason=daemon shutdown)、run_metrics(duration_s=6373.2、turns=694、Read=318/Bash=329)、error「Exit code: 143」（exit 143 成批=排水屠杀签名）；终态抢救文件 terminal-salvage-code-review-1794326531.txt 记「第六波完成（累计 170/352）」，21 个波次分片 out-*-b01..b21.jsonl 已直写落盘；续跑 code-review-1794412954 于窗口末 15:59Z 启动，其 manifest 的 redispatch_of 字段指回被杀 run。
  - 调查评估：在 code-review 车道夜间全仓审查（scheduled 周期审查）暴露。已核实事实：daemon 进程 08:36:50Z 前启动，09:47Z 主树 merge（提交 e4856d537，fix-legacy-test-failures 分支合入）动 core/ 后持旧，此后约 8 小时常规空闲自愈未获触发（该链含 300 秒空闲边沿与 1800 秒合流闸多级条件，具体为何未触发未逐项核实），至 17:47:29Z 悬空超 max_dangling_seconds（缺省 14400 秒即 4 小时，core/config.py:2760）被强制重启。根因与 2026-11-04#浪费#2、2026-11-05#浪费#1 同族：交付密集日每个动 core/ 的 merge 都让 daemon 变旧，重启必然撞上在飞 run；本窗新形态是 dangling 强制重启（设计上「不再无限等待空闲」），50 秒排水窗对 106 分钟的审查 run 结构性等不到收尾。与存量关系：11-04 窗建议（排水窗对齐 LLM 轮长 ≥300 秒、在飞 run 落 WIP checkpoint 再停、重启触发加在飞闸门）至今未立项，spec/changes/ 活跃区无承接 spec（本窗复核）；缓解面已有两道——波次分片直写落盘使 6 波发现保全、redispatch_of 续跑机制存在，把损失从「全废」收敛为「覆盖延迟」。结论：第四窗复发证实敞口稳定，属系统性缺口非一次性失误；code-review 车道被杀后需等整日调度节拍才续跑，覆盖空窗是该车道特有的加重因子。
  - 建议：重申 11-04 建议并补车道特有项：①agents.run_drain_max_seconds 提到 ≥300 秒；②dangling 强制重启前对在飞 run 落 WIP checkpoint（复用 drain-preserve 机制）再杀；③code-review 车道对被排水硬杀的全仓审查增加即时 redispatch（复用 push-retry-recovery 式周期扫描消费通道），不等下个夜间调度节拍，把剩余覆盖空窗从 22 小时压到分钟级。

- **API停滞第五窗23run合计约174分钟，聚合出口缺口五窗未落地**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：窗口内 23 个 run 累计 API 停滞（单轮 API 往返超 60 秒的等待段）约 10442 秒 ≈ 174.0 分钟纯墙钟等待，为五窗序列 92→370→175.5→210.1→174.0 的低位持平；零失败零金额损失，损失面全在墙钟，最重单 run planner-plan-redesign-chain-panel-ui（出题车道）停滞 1824.7 秒、最长单轮 352.6 秒。
  - 证据：数据摘要第 6 节 23 行 api-stall 聚合行相加得 10442.0 秒（终态指标行无 total 字段，按聚合行口径转引，与前三窗同口径）；抽 3 个档案终态 run_metrics 原值核对吻合：planner-plan-redesign-chain-panel-ui-1794364608-a1 stalls=9/max=352.6、impl-add-adjudication-auto-exec-1794367334-a1 stalls=8/max=232.7、evo-1794334713 stalls=6/max=236.1；窗口内 19 条 admin 告警中 api_round_stall_escalated（API 停滞升级信号）零出现——23 个停滞 run 全部 success 终态，被升级面 success 豁免放行（有意设计）。
  - 调查评估：在出题/实现/评审/admin/code-fix/evo 六车道普遍暴露。已核实事实：合计按聚合行口径相加、抽样与档案原值吻合；升级信号面无信号是 success 豁免使然（monitor-escalated-signal-negative-controls 修复的有意设计，2026-11-04 窗已核实），非接线缺口。根因未定、多假说并存（网关排队/长上下文/本地网络，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕口径），不预设。与存量关系：cost-observability 域 api-stall-observability 能力页现行文本仍为「纯读侧不干预」（本窗复核）；「连续两窗合计超 150 分钟即做 model 对照与收敛试验」的触发条件自 11-05 窗起持续成立，本窗两窗合计 210.1+174.0=384.1 分钟，第五窗仍无承接机制（cost-observability 域无聚合出口页、spec/changes/ 无对应 spec）。结论：持续摩擦非失控，观测闭环、聚合出口缺口第五窗，属既有建议落地拖延。
  - 建议：落 cost-observability 域聚合出口：连续两窗合计超 150 分钟时按 run_metrics 的 model 字段（本窗抽查 run 均为 glm-5.3-flash、字段齐备）出模型版本对照报告并做提示词/provider 路由收敛试验，替代逐窗人工对账；可与纯文本轮通胀响应共用一个小 spec（同数据源 run_metrics）。

### 失误
- （当日无）

### 可改进
- **daemon_errors升级面无可自愈豁免，WIP重叠重试ERROR误报重启建议**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：merge-back（实现分支合回主树）被 WIP 重叠闸门拦截期间的重复 ERROR（precheck 检查以 25-120 秒重试节奏共 4 条）被 daemon_errors 升级面判为「10 分钟窗口内复现 2 次」成 critical 告警并建议重启 daemon——该事件 7 分钟后被周期消费者自动合回自愈，重启建议零必要；若按建议重启还会硬杀当时唯一在处置的 admin run，属人工面噪音加误导 triage 的双重敞口。
  - 证据：告警 95dd9ded5c5b（daemon_errors critical，指纹 5406fd44，「10 分钟窗口内复现 2 次，建议检查根因并重启 daemon」，04:11:53Z 创建，至今 handled=False 留噪音）；ERROR 源为 worktree_manager「Merge-back blocked by WIP overlap precheck (policy=escalate)」04:11:13Z 与 04:11:38Z 两条（同一次合回的重试、间隔 25 秒）；闭环记录 c836b596ba9e（处置记录，「周期消费者 merge-only 重试成功…自动合回，无需人工处置」，04:18:12Z）；源码 core/admin_monitor.py:5065 _detect_daemon_errors 的豁免面仅有重启冷却窗、同轮孪生指纹合并与跨日同刻判别，无可自愈链路 ERROR 的签名豁免（本窗复核）。
  - 调查评估：在 add-adjudication-auto-exec 实现分支合回主树时暴露。已核实事实：ERROR 原文、告警原文、自动合回闭环记录、源码豁免面逐一度核。根因：daemon_errors 判据是纯形态级（同指纹+频次+间隔），不区分「daemon 自身故障」与「框架自愈链路的过渡态记录」——WIP 重叠 precheck 的 escalate 拦截属 wip-defer-merge-retry（WIP 阻断延迟合回，等待标志+周期自动合回）治理链的设计内中间态，自带重试与周期自动消费者，落 ERROR 行只是留痕。与存量关系：2026-11-06#可改进#1 同族（promotion lint 声明类双失败触发同类 critical 误报），其建议只点名声明类 lint、未覆盖 merge-back precheck 形态；「同 run 重试≠风暴」的判读法已入处置实践（本窗 admin 处置记录 b6e5a9c74081 即按 evidence 归属 spec 并被在飞 run 覆盖待重评），但停留在人工判读层，框架升级面未收紧。结论：判据缺口明确、同族第二例，critical 文案「建议重启 daemon」对该形态系统性误导，适合小 spec 治本。
  - 建议：二选一或并用：①daemon_errors 升级面为「带已知自愈消费者的 ERROR 签名」增加豁免名单（merge-back precheck policy=escalate、promotion lint 类），名单单源配置并注明各自的自愈消费者；②在 ERROR 源头（worktree_manager precheck）把重试窗口内的重复拦截改为同指纹聚合日志（同 run 重试不重复落 ERROR 行），从源头消除复现计数。

- **纯文本轮通胀第五窗扩散到admin/arbiter车道，响应端仍缺席**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：4 个 run 命中纯文本轮离群维度（轮数>100 且纯文本轮占比>50%，纯文本轮=无工具调用的模型回复轮）：admin 车道 105 轮中 65 轮（61.9%）、arbiter（自主裁决）车道 123 轮中 67 轮（54.5%）、planner-judge 车道 102 轮中 56 轮（54.9%）、planner-plan（出题）车道 244 轮中 135 轮（55.3%）——admin 与 arbiter 车道为首次命中，命中面从 planner 双车道扩散到四车道；复发敞口为每窗多烧一轮演化复核注意力（历史实测曾白跑一轮复核）。
  - 证据：四 run 终态 run_metrics 原值逐字段核对吻合（text_turns 65/67/56/135，model 均为 glm-5.3-flash，admin run admin-add-adjudication-auto-exec-1794370313 时长 931.1 秒）；检测 spec evo-refine-midflight-outlier-dims（离群维度细化）已归档于 spec/archive/2026-11-04-，三项交付均为观测端、无响应端定义；本窗复核 cost-observability 与 agent-runtime 两域均无响应端能力页、spec/changes/ 无承接 spec。
  - 调查评估：命中面跨四车道。已核实事实：占比、轮数与 model 字段按摘要+档案双源核对一致。根因未定（模型输出行为漂移假说，检测 spec 原文口径），token 面不可量化（该批 run 的 input_tokens=0 计量缺失）。与存量关系：planner-plan 车道已四连窗命中（11-04 一 run→11-05 三 run→11-06 两 run→本窗一 run），planner-judge 第二窗，「同车道连续两窗命中即按 model 字段做对照与提示词收敛试验」的触发条件自 11-05 起成立至今五窗，属建议落地拖延非新缺口；本窗新增信息是同一模型扩散到 admin/arbiter 两个处置链车道——二者提示词分属不同模板，扩散形态提示收敛对象可能在共享层（模型行为或公共提示词片段）而非单车道模板。结论：观测闭环后响应端落地时机已过四窗，命中面还在扩大，不应再观察。
  - 建议：落最小响应机制（与 API 停滞聚合出口同一小 spec 承接，同数据源 run_metrics）：按 model 字段出四车道对照报告，先对四连窗重灾区 planner-plan 做提示词收敛试验（如压缩逐轮叙述性输出指引），admin/arbiter 两车道留痕至第二窗命中后纳入；同时补 run_metrics 的 input_tokens 计量缺失面以支撑量化。

- **[arbiter:consolid] 纯归因拒收悬置态被 Recovery 重驱动复判直至硬上限伪冻结**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：所有「修复预算耗尽+申报拒收保持 testing」的 spec 都会在悬置约 13 分钟后被重驱动：复判必然复现同一未修复失败面，每轮烧一次全量验证与 judge 计数直至 6/5 冻结——judge_rerun_cap 冻结与人工裁决包被伪触发，裁决上下文污染（看似 judge 无进展循环，实为机制打架）；本次即实例（第 6 轮 fast-track 复判直接触顶）。
  - 证据：fenix-harness.log 04:38:33Z 受理门拒收（「保持 testing」=知识页 judge-repair-budget-alignment rev=2 明文的设计内无驱动悬置）→ 04:51:27Z event_bus「Recovery: re-triggering verify for undriven testing」直接重驱动验证 → 04:53:02Z rerun 6/5 硬上限冻结。两源互证：daemon 日志 × 知识页「纯归因收尾后车道不再调度任何后续驱动——不重验入队、不派发、不升级」口径。Recovery 的 undriven-testing 判定未豁免拒收悬置形态。；触发 run_id=arbiter-consolidate-alerts-to-ops-page-1794459182（签名 consolidate-alerts-to-ops-page::judge_rerun_cap，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 judge_rerun_cap（spec=consolidate-alerts-to-ops-page）：'consolidate-alerts-to-ops-page' judge 重跑超上限（6/5 轮），已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：Recovery 的 undriven-testing 探测豁免拒收悬置态（鉴别特征沿用知识页四项：error=拒收留痕文案 + rerun 触顶 + judge run 已归档 + verify-progress mtime 停在轮末）；或 Recovery 重驱动前查 _scenario_repair_exhausted_rounds≥1 且 error 含拒收文案时改走「唤起 Administrator 零动作结案」而非直接 re-trigger verify。

- **[arbiter:windows-] knowledge 测试基线存量簇修复（36 存量+11 顺序污染，8 文件）**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：所有带全量回归门（linux-zero-change-full-regression 型 zero-change 场景）的 SPEC 验证轮都会撞同一 47 项失败面，judge 全 env 裁决后逐一停车等人工豁免——豁免握手沦为基线腐烂的常态化绕行通道，每个含全量门的新 SPEC 都要烧一次人工裁决；11 项顺序污染（单跑通过、全量挂）持续掩盖真实通过率并放大失败面
  - 证据：.fenix/verify-evidence/windows-native-support/72-baseline-comparison.md（47 项分布与 main 2f0115801 同簇复现实测）；本 arbiter run 独立复测 pytest tests/test_knowledge.py → 13 failed, 72 passed（9.23s）；Admin 实测 .fenix/todo.md 无该基线簇登记项；触发 run_id=arbiter-windows-native-support-1794491896（签名 windows-native-support::inconclusive_loop，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 inconclusive_loop（spec=windows-native-support）：'windows-native-support' 连续 1 轮验证失败均被裁决归类 env（级二豁免握手首次命中即升级（judge 已裁决全 env），env 断言 2 条、blocked-env 场景 0 个），judge 已裁决全部失败归环境、等待人工豁免或修环境——自动重验已停止。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：立项两条线：a) 测试隔离修复——排查 knowledge 系 fixture/全局态泄漏（11 项顺序污染的根因形态）；b) 36 项存量断言逐项定性（test-defect 修断言 vs product-bug 修实现，首败形态为纯逻辑断言如 r['committed'] False）；可一并评估全量回归门的存量基线对账机制（对比 merge 前基线而非绝对全绿），避免零变化 SPEC 被存量缺口扣押

- **[arbiter:windows-] admin 直派通道越界执行人类专属 choice（grant_env_exemption）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：所有 auto-invoked admin_monitor 直派通道都可能自动执行人类专属的状态推进/质量豁免/预算/弃单动作（state-advance/terminal 档），与「豁免不得自我批准」及人类拍板专属设计直接冲突；本次已实际发生，形成未经人类追认的 env 豁免并让 spec 可自动 verified。
  - 证据：core/dashboard/data/adjudication_choices.py:587-595 将 grant_env_exemption 列入 ADMIN_CHAIN_EXCLUDED_CHOICE_IDS（人类专属）；core/pm_engine/escalation_chain.py:1176-1199 只在链路径做越界复核并转单 Arbiter；admin_monitor 直派路径无该复核，agents/administrator.md:130-133 与 prompt_builder 对非链派发表述为「处置面不受限」。实证：2026-11-12T14:08:51Z 直派 run admin-windows-native-support-1794492108 以 choice_id=grant_env_exemption 落 dispositions #de43f365243d/#5c74f1a2f00c/#eb0afd742714，STATE _env_exemptions 随之写入（daemon 日志 14:08:51Z 同链）。；触发 run_id=arbiter-windows-native-support-1794492545（签名 windows-native-support::inconclusive_loop，来源 escalation-alert）
  - 调查评估：触发信号 inconclusive_loop（spec=windows-native-support）：'windows-native-support' 连续 1 轮验证失败均被裁决归类 env（级二豁免握手首次命中即升级（judge 已裁决全 env），env 断言 2 条、blocked-env 场景 0 个），judge 已裁决全部失败归环境、等待人工豁免或修环境——自动重验已停止。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：把 ADMIN_CHAIN_EXCLUDED_CHOICE_IDS 复核下沉到执行机器 execute_choice_for_disposition/execute_adjudication_choice（按 actor/通道传参区分链上 Admin 与直派 Admin，或将直派 Admin 也纳入同一排除集）；或在 admin_monitor 直派执行前加同一白名单门并为越界 choice 落 handoff=arbiter；补守卫测试覆盖「直派通道 × 人类专属 choice」矩阵。

- **[arbiter:windows-] warning_stale_triage 裁决桶缺失**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：所有 warning_stale_triage 信号的处置无结构化出口：triage 结论无法留痕收口、场景修复载荷路径（revise_scenario_reverify）不可达，同类信号反复空转烧链上配额
  - 证据：core/pm_engine/verification/escalation.py:1128（_warning_stale_triage_alert 信号写入）但 core/dashboard/data/adjudication_choices.py 注册表无该 signal_type 的裁决桶：admin run admin-windows-native-support-1794495887 只能借用 ack_self_heal 收口，被 adjudication-choice-scope-guard 判「choice 越界（人类拍板面专属）」转单 Arbiter（本 run 即该转单），每轮复发烧一条 admin run + 一条 arbiter run；admin 处置记录 suggested_choice 已同此建议（id dda29de79b6e）；触发 run_id=arbiter-windows-native-support-1794497491（签名 windows-native-support::warning_stale_triage，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 warning_stale_triage（spec=windows-native-support）：'windows-native-support' 以下场景连续多轮均为 warning，需人工 triage 甄别是否真缺陷被悬置：linux-zero-change-full-regression（连续 2 轮）。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：按 admin 建议注册桶：①ack_triage（triage 结论留痕并收口信号，不触状态机，spec_scoped）；②桶内纳入 revise_scenario_reverify（requires_payload 不变），使场景门失效类信号可经结构化载荷走既有成对写回+证明器校验通道，替代本次的 admin 直修通道

## 2026-11-13

### 可改进
- **[arbiter:windows-] 升级链 deferred-resume 复活派发不重检让位对象收口态**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：每次链头让位（yield_to）且让位对象在让位窗内完成收口的场景，复活派发都会对已收口对象再烧一条 admin run（配额、费用与时延），且冗余 run 若误执行 choice 会对重派中的 spec 产生二次扰动（本次 menu 含 grant_env_exemption/abandon 两个高危误执行面）；同签名复现时与 arbiter 再入配额叠加放大空转
  - 证据：.fenix/logs/fenix-harness.log 15:51:52.965Z「升级信号入处置链（链头 Admin）: sig=windows-native-support::inconclusive_loop source=chain-deferred-resume:escalation-alert」+ 15:51:53.018Z「Deferred chain item resumed: chain_id=chain-1794498224984-71b6edf8 yield_to=admin-windows-native-support-1794497512」；同链创建于 15:43:44Z（与本 arbiter run 同秒）后让位给在飞 admin-1794497512，该 admin 已于 15:49:34Z 执行 revise_scenario_reverify 清停车（STATE updated 15:49:34Z status=testing、_in_inconclusive_reverify=False），复活路径仍按原派发 15:51:53Z 派出链头 admin-1794498713，其 pending 处置 078746faf2c4 推荐菜单仍是针对已不存在的停车的三选一（admin_alerts.json 两源互证）；触发 run_id=arbiter-windows-native-support-1794498224（签名 windows-native-support::warning_stale_triage，来源 escalation-alert）
  - 调查评估：触发信号 warning_stale_triage（spec=windows-native-support）：'windows-native-support' 以下场景连续多轮均为 warning，需人工 triage 甄别是否真缺陷被悬置：linux-zero-change-full-regression（连续 2 轮）。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：deferred-resume 恢复路径在派发链头前重检让位对象的处置结果（读其 disposition/终态记录与 STATE 底层字段，如 _in_inconclusive_reverify/error 停车现场已清即取消链并静默收口源信号）；或将让位对象收口事件作为链取消信号注入链痕协调单源；守卫测试覆盖「让位窗内收口 → 复活应取消」矩阵

## 2026-11-14

### 浪费
- **bigmodel 429限流连杀4run，约35美元报废**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：bigmodel.cn 429 账户级速率限制（错误码 1302「您的账户已达到速率限制」）在一小时内连杀 4 个 run attempt，合计约 4.1 小时 run 时长与 34.9 美元成本报废；编排层候选环换道 deepseek 后全部救回，交付零损失。重述 2026-11-12#浪费#2 关联形态（新根因亚型）。
  - 证据：两个 judge 复核 run（planner-judge-windows-native-support-1794499508-a1 609 秒 1.41 美元、1794503523-a1 188 秒 0.54 美元）档案尾部各 2 次 api_retry error_status=429 耗尽后接 model=「<synthetic>」占位消息与 error「Exit code: 1」；进化复核 run evo-1794500754 首段 266 轮 2261 秒 12.07 美元后 result 行原文「API Error: Request rejected (429) · [1302]…」，换道 deepseek 二段 512 轮 532 秒成功；实现 run impl-windows-native-support-1794474838-a1（跨窗边界，自查告警 16:01:53Z 落窗内）624 轮 8466 秒 20.88 美元死于 429；fenix-harness.log 三条 provider switched（16:15:35Z、17:03:35Z 候选环 429 换道、17:15:31Z）。
  - 调查评估：在 windows-native-support 收尾冲刺期（本地 00:15-01:15 实现/裁决复核/进化多车道并发）暴露。已核实事实：4 个 attempt 的 429 事件数、成本与时长逐一度核，429 响应文本自证账户级速率限制——根因确定为「收尾期多车道并发打满同一 provider 账户配额」，属确定性归因，与既往 API 停滞条目的「网关排队/长上下文/本地网络」多假说口径不同类。编排层按设计工作：车道候选环与重派换道全部救回（judge a2、evo 二段均 deepseek-flash 秒级收尾），provider-models 域候选链 failover 与瞬断治理已覆盖换道面。与存量关系：既往条目未覆盖「429 确定性限流」亚型（此前停滞均按未定假说留痕）；实损集中在「每次都烧满 api_retry×2 整轮才在重派时换道」的形态，收尾密集期复发敞口高。结论：救回链有效、零交付损，浪费形态确定且可防。
  - 建议：429 形态（error_status=429）在 run 内首次命中即触发候选环换道评估，不等 api_retry 耗尽整轮报废；收尾密集期对同一 provider 的多车道并发设软上限或派发面错峰（可与 provider-models 域瞬断治理顺带落地）。

- **API停滞第六窗回落至47.7分钟，聚合出口仍缺席**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 10 个 run 累计 API 停滞（单轮 API 往返超 60 秒的等待段）约 2861 秒 ≈ 47.7 分钟纯墙钟等待，为六窗序列 92→370→175.5→210.1→174.0→47.7 的最低位，较上窗回落 73%；零失败零金额损失。重述 2026-11-12#浪费#2（好转）。
  - 证据：数据摘要第 6 节 10 行 api-stall 聚合行相加得 2861.0 秒（终态指标行无 total 字段，按聚合行口径转引，与历窗同口径）；抽 3 个 run 终态 run_metrics 原值核对吻合：evo-1794507222（进化复核 run）stalls=4/max=170.4、planner-judge-windows-native-support-1794499508-a1 stalls=4/max=179.9、admin-fenix-harness-1794564788（主树散件 WIP 处置 run）stalls=3/max=106.6；单轮超 300 秒升级线的 run 为零，窗内 api_round_stall_escalated（API 停滞升级信号）告警零出现，两相吻合。
  - 调查评估：六车道普遍暴露但量级大幅回落（上窗 23 run 174 分钟→本窗 10 run 47.7 分钟）。已核实事实：合计按聚合行口径相加、3 run 抽样与档案原值逐项吻合；本窗最长单轮 179.9 秒，历史首次整窗无超 300 秒升级线样本。回落与 429 限流并发存在时间重叠，部分停滞或为 429 重试等待的前兆面（两条目相关但根因不同，不合并归因）。与存量关系：cost-observability 域 api-stall-observability 能力页现行口径仍为「纯读侧不干预」（本窗复核），「连续两窗合计超 150 分钟做 model 对照与收敛试验」的聚合出口建议连续第六窗未落地、spec/changes/ 无承接。结论：持续摩擦显著缓解，出口缺口降级为低优先，建议调整触发口径避免在下行走势上机械立项。
  - 建议：维持出口建议但改触发口径：停滞合计连续回升两窗（而非仅绝对值过线）时再按 run_metrics 的 model 字段出对照报告与收敛试验；本窗下行走势先留痕一窗。

- **dangling强制重启本窗再触发，0秒空排水零实损**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：stale_code_dangling_timeout（daemon 持旧代码悬空超时的强制规划性重启信号）本窗再触发一次：持旧 28954 秒（约 8 小时）超 max_dangling_seconds 28800 秒时限后强制重启；本次排水窗恰无在飞 run（0 秒空排水），零 run 被杀零实损——零损失纯靠时机，非守卫生效，「重启撞在飞 run」敞口原样保留。重述 2026-11-12#浪费#1（同族新实例，本窗零实损）。
  - 证据：告警 stale_code_dangling_timeout（17:38:22Z，warning）与日志三连逐一度核：「持旧代码已 28954s 超过 28800s 且不再等待空闲，已 touch .fenix/restart_request」→「Shutting down...」→「Drain: planned restart, drain window 50.0s, waiting runs: []」5 秒内完成，无任何 SIGTERM 行；对比上窗同链路杀掉 106 分钟全仓审查 run（50 秒排水未等到收尾）。
  - 调查评估：在 daemon 托管链暴露：当日 core/ 交付后 daemon 持旧约 8 小时，常规空闲自愈链未获触发，最终由 dangling 时限强制兜底。已核实事实：告警原文、持旧时长、排水 0 秒、无在飞被杀逐一度核；排水窗仍为 50 秒原值，与 LLM 单轮 API 往返常态 60-180 秒的结构性失配未变。与存量关系：2026-11-12#浪费#1 的三项建议（排水窗 ≥300 秒、强制重启前在飞 run 落 WIP checkpoint、code-review 被杀后即时 redispatch）至今未立项，spec/changes/ 活跃区无承接（本窗复核）；本窗是同族第四窗复发，本窗零实损仅因重启落在车道间隙。结论：敞口稳定，属系统性缺口非一次性失误，本次结果不可复制。
  - 建议：重申 2026-11-12#浪费#1 建议立项：agents.run_drain_max_seconds 提到 ≥300 秒；强制重启前对在飞 run 落 WIP checkpoint（复用 drain-preserve 机制）再杀；code-review 车道被排水硬杀后即时 redispatch 不等夜间调度节拍。

### 失误
- （当日无）

### 可改进
- **429死亡run被收尾链记success，幻影成功3例**
  - 自进化：问题部分成立 / 建议不合理 / — 不需要
  - 影响：3 个死于 429 的 run（1 个实现 run 624 轮 2.35 小时、2 个裁决复核 run）被 daemon 收尾链记 terminal=success，窗内 runs 统计「失败: 0」失真；框架自查信号 self_review_phantom_failure（自省分类疑幻影失败）窗内 3 连发留人工核对，无自动重定性动作。复发敞口：每次 429 死亡都会污染成功统计并烧一轮人工核对注意力。
  - 证据：三条自查告警（16:01:53Z impl-windows-native-support-1794474838-a1、16:03:19Z 两个 judge run 同秒成对）原文「按产物侧归因（Exit code: 1）判 failed，但 daemon 侧 run_metrics terminal=success——不计入失败统计，请人工核对分类器是否仍有漏网」；两个 judge run 档案尾部形态一致：api_retry error_status=429 两次耗尽 → model=「<synthetic>」占位 assistant 消息 → result 行（成本已计 1.41/0.54 美元）→ error「Exit code: 1」，daemon 收尾链按 result 行存在记 success。
  - 调查评估：在 windows-native-support 验证/实现收尾链暴露，由自省分类器自查面捕获。已核实事实：三 run 的 429 事件与「合成消息+result 行+非零退出」收尾形态逐一度核；judge 链的重派（a2）正常发生，说明产物级重派判定与 run 级 success 分类并存、重派未受影响。根因：收尾分类以「result 行存在」为主判据，未交叉核验 exit_code 与尾部 synthetic 标记，产物侧失败被记账面吞掉；自查信号已按设计捕获并豁免失败计数（负控面工作正常），但信号止于留人工核对、不回写终态。与存量关系：run-resilience 域失败分类与错误归因降噪能力页未覆盖「CLI 合成收尾」形态；CLI 退出码与 result 行分叉此前以「已知 CLI 启动噪声」口径带过，本窗实锤为 429 死亡的系统性形态（3/3 同型）。结论：观测已闭环（信号+豁免双保险），缺口在收尾分类的终态写点，确定性可修。
  - 建议：收尾链对「exit_code≠0 且尾部 assistant 为 <synthetic>」的 run 改记 failed（或 partial），使失败统计与幻影识别不依赖自查信号兜底；self_review_phantom_failure 信号降级为回归守卫。

- **spec_amendment双告警唤起admin并发处置**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：windows-native-support 的 spec_amendment_inflight（主树 spec 目录在实现分支在飞期间被修订的观察型预警）两条不同指纹告警在 18 秒内先后唤起两条 admin run，并发处置同一主题约 3 分钟，结论完全相同——重复约 8 分钟 run 时长与双份处置劳动；若两条 run 结论分歧会对同 spec 形成二次处置扰动，属竞态风险面。
  - 证据：两条处置终态日志「处置终态（result=resolved）已回写信号 handled=true」分别指向告警 c837797b2022 与 42f1ed95c621（均为 spec_amendment_inflight）；两 run 档案 span 重叠：admin-windows-native-support-1794503555（17:12:35→17:15:55Z，9 轮）与 admin-windows-native-support-1794503573（17:12:53→17:17:27Z，11 轮）；两告警指纹不同（d686660e6ab1 1 个修订 / 9a08ceaed5c8 2 个修订）系指纹机制设计内行为（提交集变化即新指纹）。
  - 调查评估：在 windows-native-support 收尾期暴露：验证修复轮在主树提交 spec 文档修订（0e0c67d68、8e712ff69）恰逢实现分支在飞，观察型预警两次成条。已核实事实：双 run span 重叠 3 分钟、两条 handled 回写、两告警指纹差异逐一度核；指纹去重按 spec-amendment-watch 能力页设计工作（同提交集合不成条，窗内无同指纹重复），缺口在唤起侧——「同 spec 已有处置中 admin run」时第二次唤起未让位、未合并、未去重。与存量关系：2026-11-13#可改进#1（升级链 deferred-resume 复活派发不重检让位对象收口态）同族——同属 admin 唤起协调面缺状态重检，本窗实例是「唤起侧并发」形态，补齐该条目未覆盖的半边；处置结论一致零损害（两者均定性观察型预警、风险已自然消解）。结论：本窗代价小（约 8 分钟重复劳动），但双 run 真并发实锤了竞态敞口，与 11-13 条目合并立项最小。
  - 建议：admin 唤起入口加同 spec 在飞守卫：已有处置中 admin run 时第二次唤起改登记关联或让位等待；与 2026-11-13#可改进#1 的复活重检合并为「admin 唤起协调守卫」小 spec（唤起前重检在飞与收口态两个方向），守卫测试覆盖「并发唤起×复活」矩阵。

- **纯文本轮通胀扩散到impl车道，响应端仍缺席**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：本窗仅 1 个 run 命中纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）：实现 run impl-windows-native-support-1794501550-a1 145 轮中 82 轮（56.6%），同一模型 glm-5.3-flash——命中量从上窗 4 run 收敛至 1，但车道面新增 impl（累计六车道）；响应端（模型对照+提示词收敛试验）连续第六窗无机制承接。重述 2026-11-12#可改进#2（命中收敛但车道扩散）。
  - 证据：数据摘要初筛离群行与该 run 终态 run_metrics 原值逐字段吻合（turns=145/text_turns=82/model=glm-5.3-flash，停滞后 success 收尾）；上窗命中的 planner-plan（三连窗重灾区）、planner-judge、admin、arbiter、code-fix 车道本窗全部零命中；cost-observability 域无响应端能力页、spec/changes/ 无承接 spec（本窗复核）。
  - 调查评估：在 windows-native-support 实现车道暴露，为该离群维第六窗命中。已核实事实：唯一命中 run 的指标与模型字段逐一度核；换道 deepseek 收尾的 run 纯文本占比仅 7%（evo-1794500754 二段 512 轮 36 轮），与 glm 命中 run 形成鲜明对照——「模型输出行为漂移」假说获得新的旁证方向（可能收敛于 provider/模型混合路由），但样本不足、假说未证实仅留痕。与存量关系：检测端（evo-refine-midflight-outlier-dims 归档件）闭环，「同车道连续两窗命中即做收敛试验」的触发条件自 11-05 起持续成立，本窗 planner-plan 中断使同车道连窗计数归零、impl 车道则记首窗。结论：恶化趋势暂缓，响应端缺口原样，impl 车道若下窗再命中即构成新连窗。
  - 建议：维持既有最小响应定义（同车道连续两窗命中→按 model 字段对照+提示词收敛试验，可与 API 停滞出口同一小 spec 承接，同数据源 run_metrics）；本窗 impl 命中留痕为该车道首窗，并留一窗观察「deepseek 占比低」的旁证是否复现。

## 2026-11-15

### 失误
- （当日无）

### 可改进
- **幻影成功分类缺口未修，两条自查告警超24小时无人消费**
  - 自进化：问题部分成立 / 建议不合理 / — 不需要
  - 影响：上窗 3 例幻影成功（死于 429 限流的 run 被收尾链按 result 行存在记 terminal=success）的分类写点缺口未修复，本窗零新实例（runs 统计失败 0、无新 429 死亡）；但对应两条升级告警已超 24 小时未处理并各触发一次超期提醒，人工核对请求持续空挂成提醒面噪音。重述 2026-11-14#可改进#1（持续）。
  - 证据：告警 cbfda9c9f490 与 aad34f3dea9b（self_review_phantom_failure——自省分类疑幻影失败信号，指向 1794499508-a1/1794503523-a1 两个裁决复核 run）created 均为 11-14 00:03-00:04 本地、handled=false 至今，即数据摘要「超24h 未处理提醒 2 条」本体；grep core/ 该信号仅 core/self_review.py 一处（产出侧），无裁决桶或自动消费面；本窗 core/self_review.py 唯一改动为提交 9ab956db4（code-fix 批次，尾窗读内存 deque 改造）与收尾分类无关。
  - 调查评估：在 windows-native-support 收尾链遗留（上窗 429 收尾密集期死亡 3 run）暴露。已核实事实：两告警台账原文、created/handled 字段、信号消费面（仅人工）、本窗零新实例逐一度核。根因同 2026-11-14#可改进#1：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 synthetic（CLI 合成占位）标记，产物侧失败被记账面吞掉；自查信号按设计止于人工核对（负控豁免面工作正常），但无人值守夜间系统里人工核对天然滞后，告警即老化。与存量关系：run-resilience 域失败分类能力页未覆盖 CLI 合成收尾形态，缺口开放；修复未落地期间每次 429 收尾期复发都会再污染成功统计并新增老化告警。结论：确定性可修、等待落实，本窗唯一新信息是告警老化进入超期提醒循环。
  - 建议：同 2026-11-14#可改进#1：收尾链对「exit_code≠0 且尾部 assistant 为 <synthetic>」的 run 改记 failed/partial，使失败统计与幻影识别不依赖自查信号兜底；两条存量告警在人工核对或修复落地时清账，防提醒面持续空转。

## 2026-11-16

### 失误
- （当日无）

### 可改进
- **[arbiter:evo-fix-] 自进化立项同根因查重缺失（56 秒窗口双 SPEC 同目标）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：自进化车道同根因双立项时，重复 SPEC 必然走完 评审×2 否决→冻结→升级链（Admin 让位+Arbiter 调查）→人工裁决 全链：每次实测浪费 2 轮评审 run（本次复评 $0.633）+ 1 轮 arbiter 预算 + 人工裁决成本，并在 STATE 留下占位冻结条目；若兄弟交付晚于重复 SPEC 评审，还会产出重复实现撞车。
  - 证据：.fenix/STATE.md:2764-2767（evo-self-review-window-terminal-attribution created 2026-11-16T13:28:36Z）与 :2999-3002（evo-fix-self-review-window-gap created 2026-11-16T13:29:32Z，晚 56 秒）：两者 proposal 同述「夜间审查 run 起点亚秒级早于窗口锚点被整只漏计」，交付面完全重叠（core/self_review.py 改造 + tests/test_self_review_window_attribution.py）；兄弟已 pushed 合入（commit 7bbc1712c..14796d7ea），本 SPEC 评审两轮否决冻结转人工（.fenix/runs/spec-review-evo-fix-self-review-window-gap-a79f32-1794839434.jsonl），升级链空烧 Arbiter 一轮。既有查重仅在 drafts 消费侧按能力名目录查重，SPEC 注册层（物化 spec/changes 条目时刻）无同根因/同交付面对账。；触发 run_id=arbiter-evo-fix-self-review-window-gap-1794839678（签名 evo-fix-self-review-window-gap::spec-review-rejected，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 spec-review-rejected（spec=evo-fix-self-review-window-gap）：'evo-fix-self-review-window-gap' 方案连续 2 次被评审否决（已自动复评 1 次仍不成立），需人工修订方案或撤销（blocking findings: 复评逐条重裁上轮 blocking（非沿用）：本 SPEC 的前提是「core/self_review.py 窗口归属判据按 run 起点时刻过滤、两窗都不可见、属待修观测缺口」（proposal.md:3、tasks.md:12 单点改造 _bounded_per_run_scan）。实测 main 树：该判据已被兄弟 SPEC 的合入实现改为终态归属——core/self_review.py:462 _run。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：①SPEC 物化注册前对 spec/changes/ 与 STATE 活跃条目做主题/交付面对账（同改文件+同能力域即拦截或合并）；②蒸馏条目消费侧按发现指纹（同根因证据锚点，如同指 core/self_review.py 窗口归属）单飞；③把「目标能力是否已在主干交付」的实测预检从评审门前移到立项 lint（立项前抽查主干代码锚点），命中即拒绝物化并回写 todo。

- **幻影成功分类缺口未修，两条自查告警超期翻倍至48小时（恶化）**
  - 自进化：问题部分成立 / 建议不合理 / — 不需要
  - 影响：上上窗 3 例幻影成功（死于 429 限流的 run 被收尾链按 result 行存在记 terminal=success）的分类写点缺口连续第三窗未修复，本窗零新实例（runs 统计失败 0、窗内零 429 事件）；但对应两条升级告警的超期龄期从 24 小时翻倍到 48.06 小时，超期提醒持续空挂成提醒面噪音。重述 2026-11-14#可改进#1、2026-11-15#可改进#3（持续，超期恶化）。
  - 证据：告警 cbfda9c9f490 与 aad34f3dea9b（self_review_phantom_failure，自省分类疑幻影失败信号，分别指向裁决复核 run planner-judge-windows-native-support-1794499508-a1 与 1794503523-a1）created 均为 2026-11-13T16:03:19Z、handled=false 至本窗窗末（48.06 小时），即数据摘要「超24h 未处理提醒 2 条」本体；grep core/ 该信号仅 core/self_review.py 产出侧一处、无裁决桶或自动消费面；本窗 core/self_review.py 零改动；窗内 grep 429/限流关键词零真实命中（3 条为数字巧合）。
  - 调查评估：在 windows-native-support 收尾链遗留暴露（429 死亡 run 的收尾分类写点缺口）。已核实事实：两告警台账字段、48.06 小时超期、产出侧唯一、本窗零新实例与零 429 逐一度核。根因同前两窗结论：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 assistant 为 <synthetic>（CLI 合成占位消息）标记，产物侧失败被记账面吞掉；自查信号按设计止于人工核对（负控豁免面工作正常），无人值守夜间系统里人工核对天然滞后，告警即老化。与存量关系：run-resilience 域失败分类能力页未覆盖 CLI 合成收尾形态，spec/changes/ 55 个活跃 spec 无承接（本窗复核）。结论：确定性可修、等待落实第三窗；修复未落地期间每次 429 收尾期复发都会再污染成功统计并新增老化告警，本窗零复发属 provider 侧平静非防线生效。
  - 建议：同 2026-11-14#可改进#1：收尾链对「exit_code≠0 且尾部 assistant 为 <synthetic>」的 run 改记 failed/partial，使失败统计与幻影识别不依赖自查信号兜底；两条存量告警在人工核对或修复落地时清账，防提醒面持续空转。

## 2026-11-17

### 浪费
- **merge-back WIP重叠拦截空转12分钟：6轮ERROR循环、误报重启建议、闭环后冗余唤起与迟到重投**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：fix-windows-service-userprofile（Windows 服务 USERPROFILE 修复 spec）实现分支合回主树被用户主树未提交改动重叠闸门拦截，11:43:47Z 起以约 2 分钟节奏重试 6 轮后于 11:53:53Z 等待超限转人工，实际 11:55:58Z 由 admin 收编 WIP 后 11:56:00Z 合回成功——管线净延迟约 12 分钟，交付零损失，噪音代价为 6 条 ERROR、5 条告警（含 2 条 daemon_errors critical 误建议重启 daemon 且至今未处理）与 1 次闭环后的冗余 admin 唤起。
  - 证据：ERROR 循环：worktree_manager「Merge-back blocked by WIP overlap precheck (policy=escalate)」11:43:47-11:53:53 共 6 条（间隔约 2 分钟）加 pm_engine「WIP 延迟合回等待超限——已停止自动重试」收尾；daemon_errors critical 告警 d8ef701ddc92 与 dfc9977c57cb（指纹 abbcf28b，11:45:16Z，「建议检查根因并重启 daemon」，handled=False 至窗末）；mergeback_wip_defer_stuck（WIP 延迟合回等待超限信号）告警链 703904266295（11:53:53Z）→ 5354c859723c（12:00:17Z「Administrator 处置中」，唤起 run admin-fix-windows-service-userprofile-1794830417）→ de3f9e698b59（12:05:32Z「降级告警迟到重投：分支已成功合回、告警 pending 滞留被周期重投唤起处置已闭环的困境」）；收编提交 132490e0c（11:55:58Z「admin: 收编 settings 深链预选 WIP 解除 merge-back 重叠闸门」）与合回提交 9df3de055（11:56:00Z）；该 spec 五个分支经 git branch --merged main 核对全部已并入、分支相对 main 零残留提交。
  - 调查评估：在该 spec 实现分支合回主树时暴露，重叠源是用户在主树的 settings 页未提交改动（已知摩擦面）。已核实事实：ERROR 节奏、超限时点、admin 收编、两秒后合回、五分支零丢弃逐一度核。根因分层：拦截与等待超限是 wip-defer-merge-retry（WIP 阻断延迟合回，等待标志+周期自动合回）治理链的设计内行为，收编出口有效；噪音面有三——daemon_errors 升级面把自愈链过渡态 ERROR 判 critical（修复合入见 resolved）、等待超限升级路径与 admin 收编竞态产生冗余二次唤起（12:00 唤起时 11:56 已合回）、告警闭环后 pending 滞留仍被周期重投（12:05 迟到重投自证）。与存量关系：11-12#可改进#1 已修复合入；冗余唤起与 11-13/11-14 admin 唤起协调条目同族但属「超限升级不重检收口态」形态。结论：交付零损、实损为约 12 分钟管线延迟与告警噪音，收编出口按设计工作。
  - 建议：等待超限升级派发前重检合回收口态（分支已并入或 spec 已推进 testing 即取消唤起）；告警闭环时同步撤 pending 防迟到重投；两条 daemon_errors 告警（指纹 abbcf28b）人工清账。

### 失误
- （当日无）

### 可改进
- **自进化条目批量接受失败20条：进程内NameError被fail-closed误标SPEC名冲突，验收延迟约4.2小时**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：自进化车道（蒸馏条目复核→SPEC 立项）一批 20 个条目在 3 秒内全部接受失败，被误报为「SPEC 名冲突无法消解」，实际根因是 STATE 读取路径抛出 name 'self' is not defined 内部异常、被 fail-closed 保守判冲突；条目延至当晚 23:00-23:01 下一接受批次才恢复立项，净损失约 4.2 小时验收延迟，外加 20 条误导性升级告警全部滞留未处理（复发敞口：每次同类异常都会整批毒化且无自动重试）。
  - 证据：admin_alerts 台账 2026-11-16T10:44:21.107 至 10:44:24.128Z 连续 20 条 self-evolution 告警「自进化条目 <hash> 接受失败：SPEC 名冲突无法消解」全部 handled=False（数据摘要第 3 节只列出其中 4 条）；fenix-harness.log 同批 40 条 WARNING「evolution: 读取 STATE 判定重名失败，保守按冲突处理: name 'self' is not defined」（first/last 均在该 3 秒窗内，每条目基名与加后缀名各判一次）；误报文案出处 core/evolution.py:1750 resolve_spec_name 的 fail-closed 分支（STATE 读取故障保守判冲突）；.fenix/evolution/items.jsonl 台账现存 100 条目仅 analyzed=65/accepted=35、零 draft_failed 残留（已全部恢复），本地 23:00-23:01 的 15 条 spec 提交与 4 条标记回写提交即恢复批次。
  - 调查评估：在自进化条目接受车道批量消费蒸馏产物时暴露。已核实事实：告警条数、异常文本、时间聚集、台账恢复、恢复批次提交逐一度核；异常「name 'self' is not defined」说明 state_machine 对象的 read_all 在旧 daemon 进程内处于坏形态（具体缺陷点未核实——重启后 23:00 批次正常暗示进程局部性，但无直接代码锚点，根因写到形态层不预设）。与存量关系：2026-11-16#可改进#1（立项同根因查重缺失）同在物化层但根因不同（那是真查重缺失，本例是内部异常误标）；fail-closed 设计本身正确（防覆盖同名条目），缺口在异常文本不进告警导致误标排障方向，以及 draft_failed 无自动重试通道（本次靠 daemon 重启恢复属偶然）。结论：可起草性高的小 spec，双改动点明确。
  - 建议：①resolve_spec_name 的保守冲突告警把异常文本（如 NameError 详情）带进 admin 告警 description，区分「内部异常」与「真名冲突」；②draft_failed 条目增加低频自动重试（随下一接受批次重试一次为限）；③排查 read_all 在接受路径抛 NameError 的具体缺陷点（当前代码未复现，需对旧进程对象形态取证或补诊断日志）。

- **蒸馏run统计面假失败：窗内唯一失败实为成功落库，疑似把result文本「ADR零产出」误当失败标记**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：本窗运行摘要把唯一的「失败」记在知识蒸馏 run（knowledge-distiller-evo-fix-distill-retry-ledger-auto-close）头上，标失败 marker=零产出；但该 run 实际成功完成并把蒸馏内容落库（提交 e47694b87），run 档案自查六项全部通过——统计面与事实相反，属假失败（幻影成功的镜像形态）；复发敞口为每轮摘要的失败计数不可信，消费方（含每日自省的失败判读与告警分诊）会被系统性误导。
  - 证据：run 档案 .fenix/runs/archive/knowledge-distiller-evo-fix-distill-retry-ledger-auto-close-1794838627.jsonl 仅三行：started 22:17:07（本地 UTC+8）、round 22:25:06、result 22:25:08，result 文本「机器校验 0 违规，自查六项全部通过…ADR 零产出…」并载 commit=e47694b87；git show e47694b87 核实为蒸馏落库提交（22:25:08）内容属实；同一摘要却将该 run 记为「失败 marker=零产出」。
  - 调查评估：在每日自省对失败计数取数时暴露：成功 run 的 result 文本里出现「ADR 零产出」这类正常自述（该轮蒸馏产出知识页而非 ADR），统计取数点疑似把 result 文本子串当失败标记匹配（子串匹配假说未核实代码，判据缺陷或取数错位两假说并存，根因未定）。与存量关系：2026-11-14#可改进#1 的幻影成功是「失败被记成功」，本例是反向「成功被记失败」，同门（收尾分类与 result 行矛盾的对账缺失）镜像两态。结论：失败分类应以结构化字段（status/exit 码/commit 非空）为准，文本匹配取数点需定位修复；证据只到形态层，不预设具体实现。
  - 建议：①失败判读改以结构化字段为准：result 行含非空 commit 或 status=success 即成功；②定位摘要「零产出」marker 的取数点，消除对 result 文本的子串匹配；③下窗核对失败计数应归零（该 run 已成功），若仍非零说明判据未修。

### 知识真相源
- [ ] knowledge-distill 重试：归档 evo-impl-worktree-preservation-refs, evo-scenario-exec-tree-isolation — run 失败: claude 进程非零退出（exit=1）；stderr 尾部: Claude Code doesn't recognize the model "glm-5.3-flash", so it assumes a context window of 200k tokens. Update Claude Code, or see https://code.claude.com/docs/en/model-config#correct-the-window-for-a-gateway-or-custom-model-id to set the window. [claude-code:unrecognized_model] {"model":"glm-5.3-flash","query_source":"sdk"}；拒识形态 unrecognized_model（生效模型名 glm-5.3-flash，显式传名仍被拒属确定性失败），不重试 <!-- distill-retry: suspended=2026-12-06 -->

## 2026-11-18

### 失误
- **quality-gates.json形态漂移再现双spec四告警，写侧校验缺口持续开放**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：两个 spec 的实现收尾把 quality-gates.json（验证质量门状态文件）写坏，四条宽松对账告警放行零拒收零重派；形状清单新增第四种形状「顶层缺 gates 对象」，复发敞口为下次漂移撞严格门时重演终点拒收-重派周期（11-03 实测代价 48 分钟 run 被拒），且本窗一次连坏两个 spec 显示惯性面在扩大。
  - 证据：告警 80d9aaa834bd 与 9f93452252b6（evo-drain-inflight-run-protection，11-16T16:11Z，「顶层缺 gates 对象」）与 f345240f1af1、6e97006e2b6d（evo-scenario-exec-tree-isolation，11-16T16:26Z，「顶层 gates 键非对象（实际类型 list）」），四条 handled=False 至今；两 spec 实现分支分别于 11-17 00:11（b75f35fd2）与 00:26（721ec20b6）合入主树。
  - 调查评估：在两 spec 实现收尾写盘时暴露，为 2026-11-06#失误#1 的复发（该条目已滚出近 3 日窗口，本条重新登记）。已核实事实：四条告警原文、对象路径、两 spec 合入时刻逐一度核。根因同 11-06 结论：quality-gates.json 由实现 run 自由写盘、写侧无 schema 校验，monitor 按「宽松对账、仅告警放行」设计放行，执行层得不到硬反馈，漂移惯性延续。形状史盘点：11-03 枚举漂移「pass」（合法值 passed）、11-06 结构漂移「list 冒充对象」、本窗「缺 gates 对象」新增存在维且「list」形状再现——枚举、结构、存在三个维度均有实例。与存量关系：11-06 建议（共享写侧校验：顶层 gates 必须对象、status 枚举限 passed；写后自检并入 implementer 收尾自检清单）至今未立项，grep spec/changes/ 全部 proposal 无 quality-gates 写侧校验承接（本窗复核）；同族 11-05#失误#1 的 task_gate 对账建议同样未落地。结论：执行惯性点+写侧校验缺口，确定性可修，双 spec 同窗复发证明靠告警留痕无法自愈。
  - 建议：落共享写侧校验（顶层 gates 必须对象、status 枚举限 passed），并把写后自检并入 implementer 收尾自检清单（与 tasks.md 勾选↔TaskUpdate done_ids 对账项同批落地）；四条存量告警随修复落地人工清账。

### 可改进
- **蒸馏重试欠账无终局出口，同日8例成功反证unrecognized_model确定性判读**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：两个已归档 spec（evo-impl-worktree-preservation-refs、evo-scenario-exec-tree-isolation）的知识蒸馏自 11-17 00:29 失败后 24 小时+无人重试，归档件知识页持续缺位，重试欠账催办告警每 24 小时空转一拍；失败被标「确定性失败不重试」导致永不重试，但同日 08:51-11:22 的 8 个蒸馏 run 同模型全部成功，反证其为瞬态故障。
  - 证据：失败档案 knowledge-distiller-evo-impl-worktree-preservation-refs-1794846597.jsonl 仅 3 行：started（11-17T00:29:57+08:00）+ error「Claude Code doesn't recognize the model "glm-5.3-flash"…（exit=1）」（即数据摘要「秒挂: 1」本体）；留痕提交 78864f6b8（11-17 00:34，仅 spec/knowledge/log.md +1 行，失败登记非落库）；催办告警 6e387534fa53（11-17T16:04Z，「重试台账欠账超 24 小时未重试（1 条）」）；对照同日 8 个 knowledge-distiller run 档案尾部全部 result 成功且产物落库（提交 209591335、02b84e16d、8e739ce28、138e5f330 等），模型同为 glm-5.3-flash。
  - 调查评估：在蒸馏车道消费两归档件时暴露，同时构成对 2026-11-17#知识真相源#1 归因的显式更正。已核实事实：失败档案 3 行形态、留痕提交仅改 log.md、催办时刻（失败后约 23.6 小时）、同模型 8 连成功逐一度核。归因更正：上窗判读「生效模型名 glm-5.3-flash 显式传名仍被拒属确定性失败，不重试」被同日 8 小时后同模型蒸馏 8 连成功证伪——00:29 的拒识是瞬态（CLI/网关瞬时故障假说，具体机制未核实不预设），按确定性终局处理使两条归档知识（实现产物保全引用、场景执行树隔离）欠账至今。与存量关系：spec/changes/evo-fix-distill-retry-ledger-auto-close（已合入）只治「成功落库的假欠账自动闭环」与「催办去重持久化」，其范围外明文「不自动重试蒸馏」——本窗缺口恰在其范围外：被判定「不重试」的行无终局出口（无放弃登记、无自动勾选、无降频），欠账行将每 24 小时催办空转直至人工介入；该两 spec 恰是 11-17 窗重试登记（提交 55ad46ead）的对象，欠账即其延续。结论：瞬态被误标确定性+台账无终局出口，双缺口确定性可修。
  - 建议：①unrecognized_model 形态改判「疑似瞬态」，允许次日节拍低频重试一次验证后再降级不重试；②重试台账对「决定不重试」的行补终局出口（登记放弃原因并自动勾选，或降级为低频月度提醒），消除每 24 小时催办空转；③人工触发一次两 spec 蒸馏补账或勾选 todo 台账行。

- **归档spec的冻结告警滞留近一天，归档后仍老化升级至critical**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：重复立项 spec evo-fix-self-review-window-gap（11-16 窗 56 秒双 SPEC 同目标的重复方）已于 11-16 归档出清，但其评审否决冻结挂起的 pending 处置告警在归档后继续老化升级两次（120 分钟 warning、360 分钟 critical），两条 handled=False 滞留约 19-23 小时，人工面持续挂无效待办。
  - 证据：归档提交 3e18548f3（11-16 23:18 本地，把该 spec 移入 spec/archive/2026-11-16-）；告警 60b032af99b0（disposition，「告警老化升级（warning）：pending 超 120 分钟仍未人工处置（推荐 abandon）」，11-16T16:43Z=归档后约 85 分钟）与 b1b142eb677a（「告警老化升级（critical）：pending 超 360 分钟」，11-16T20:43Z=归档后约 5.4 小时），两条 handled=False 至今。
  - 调查评估：在该重复 spec 走完全链（评审否决×2→冻结挂 pending→归档出清）后暴露。已核实事实：归档提交时刻、两条 aging 告警创建时刻均在归档之后、handled 状态逐一度核。根因：告警生命周期与 spec 终态无联动——spec 归档/撤销后其关联 pending 告警不被扫描闭合，aging 升级器只看告警自身 pending 时长、不核验关联 spec 是否已终态，于是对已不存在的裁决对象继续按节拍升级。与存量关系：该 spec 是 2026-11-16#可改进#1（自进化立项同根因查重缺失）的实证件，其走完全链后残留告警尾账属该条目成本预估的追加验证；add-spec-softdelete-alert-linkage（11-17 10:48 合入）已建「软删除联动关闭关联告警」通道，但归档与撤销终态路径无同类联动。结论：告警卫生缺口，单例代价小（告警噪音与人工核对注意力）但每例滞留以小时-天计，与软删除联动同模式可修。
  - 建议：把软删除联动模式扩展到归档/撤销终态：spec 终态迁移时联动关闭其关联 pending/aging 告警；或在 aging 升级前核验关联 spec 是否已终态，终态即静默闭合留痕；两条存量告警人工清账。

- **幻影成功分类缺口未修超96小时，两条自查告警四天无人消费（恶化）**
  - 自进化：问题部分成立 / 建议不合理 / — 不需要
  - 影响：3 例幻影成功（死于 429 限流的 run 被收尾链按 result 行存在记 terminal=success）的分类写点缺口连续第四窗未修复，本窗零新实例（窗内零 429 死亡）；对应两条升级告警超期龄期达 4 天（96 小时），超期提醒持续空挂成提醒面噪音。
  - 证据：告警 cbfda9c9f490 与 aad34f3dea9b（self_review_phantom_failure，自省分类疑幻影失败信号，分别指向裁决复核 run planner-judge-windows-native-support-1794499508-a1 与 1794503523-a1）created 均为 11-13T16:03Z、handled=False 至本窗窗末恰 4 天（数据摘要「已登记 4 天 0 小时未处理」两条即此）；grep core/ 该信号仅产出侧一处、无裁决桶或自动消费面；窗内收尾分类相关代码零改动。
  - 调查评估：在 windows-native-support 收尾链遗留（11-13 窗 429 收尾密集期死亡 3 run）暴露。已核实事实：两条告警台账字段、4 天龄期、产出侧唯一、本窗零新实例与零 429 事件逐一度核。根因同前三窗结论：收尾分类以 result 行存在为主判据，不交叉核验 exit_code 与尾部 assistant 为 <synthetic>（CLI 合成占位消息）标记，产物侧失败被记账面吞掉；自查信号按设计止于人工核对（负控豁免面正常），无人值守夜间系统里人工核对天然滞后，告警持续老化。与存量关系：run-resilience 域失败分类能力页未覆盖 CLI 合成收尾形态；11-17 窗自省因窗内零复发未重述，本窗摘要超期提醒再现证明问题仍开放。结论：确定性可修、第四窗开放；本窗零复发属 provider 侧平静非防线生效。
  - 建议：收尾链对「exit_code≠0 且尾部 assistant 为 <synthetic>」的 run 改记 failed/partial，使失败统计与幻影识别不依赖自查信号兜底；两条存量告警在修复落地或人工核对时清账，防提醒面持续空转。

- **纯文本轮通胀第十窗2命中，机制生效后占比未收敛且回填一成一败**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗 2 个 run 命中且同车道（impl）：占比 51.1% 与 50.4%，均为 glm-5.3-flash 成功收尾——输出纪律机制生效后首窗即见命中，占比与历史七窗命中形态同量级未收敛；input_tokens 回填机制一成一败，token 量化面仍半盲。
  - 证据：数据摘要第 6 节初筛离群两行原始值；两 run 终态 run_metrics 逐字段核对：impl-add-chain-quota-paging-1794880658-a1（turns=225/text_turns=115/input_tokens=134950，回填生效）与 impl-evo-scenario-exec-tree-isolation-1794842615-a1（turns=371/text_turns=187/input_tokens=0，回填未生效）；响应机制 evo-text-turn-inflation-response 的 2.1 输出纪律仅覆盖 planner-plan 车道，impl 不在其覆盖面。
  - 调查评估：在两个 impl run 暴露，为响应机制（11-17 00:01 合入、随 daemon 11-17 10:59:29 重启生效）生效后首窗观察。已核实事实：两 run 占比、model 字段、input_tokens 值逐一度核。机制覆盖面：输出纪律按设计先治重灾区 planner-plan 车道，impl 车道命中属预期内未覆盖面而非机制失效；1.1 的 input_tokens 回填对同窗两 run 一成一败，1794842615-a1 的流内 usage 缺失形态未核实，回填源依赖待查。样本一窗不足以判定机制有效性：planner-plan 车道本窗零命中是初步正面信号，但 impl 占比 50.4%/51.1% 与历史同量级。结论：观察性条目——机制方向未证伪，覆盖面扩展与回填补盲留痕待续窗验证。
  - 建议：连续观察 2-3 窗 impl 车道占比与 planner-plan 占比分化（若 planner-plan 收敛而 impl 持续超线，则评估输出纪律扩展到 impl 车道）；核查 1.1 回填对 1794842615-a1 形态未生效的具体缺失源并补齐。

## 2026-11-19

### 失误
- （当日无）

### 可改进
- **幻影成功分类缺口第五窗开放，两条自查告警满5天无人消费（恶化）**
  - 自进化：问题部分成立 / 建议不合理 / — 不需要
  - 影响：3 例幻影成功（死于 429 限流的 run 被收尾链按 result 行存在记 terminal=success）的分类写点缺口连续第五窗未修复，本窗零新实例（窗内零 429 死亡、失败统计零失真）；但两条升级告警龄期恰满 5 天，超期提醒持续空挂。修复缺位下每次 429 收尾期复发都会再污染成功统计并新增老化告警（11-14 窗实测单次复发伴生约 35 美元 run 报废）。
  - 证据：告警 cbfda9c9f490 与 aad34f3dea9b（self_review_phantom_failure，自省分类疑幻影失败信号，分别指向裁决复核 run planner-judge-windows-native-support-1794499508-a1 与 1794503523-a1）created 均为 2026-11-13T16:03 UTC、handled=false 至本窗窗末恰 5 天（数据摘要「已登记 5 天 0 小时未处理」两条即此）；同族第三条 287fbb68e971（11-12 创建）已人工清账（handled=true），证明清账动作可行但未覆盖剩余两条。grep core/ 该信号仅 core/self_review.py 产出侧一处、无裁决桶或自动消费面，窗内收尾分类相关代码零改动。
  - 调查评估：在 windows-native-support 收尾链遗留（11-13 窗 429 收尾密集期死亡 3 run）暴露，重述 2026-11-18#可改进#3（恶化）。已核实事实：两条告警台账字段、5 天龄期、产出侧唯一、本窗零新实例与零 429 事件逐一度核。根因同前四窗结论：收尾分类以 result 行存在为主判据，不交叉核验 exit_code 与尾部 assistant 为 <synthetic>（CLI 合成占位消息）标记，产物侧失败被记账面吞掉；自查信号按设计止于人工核对（负控豁免面正常），无人值守夜间系统里人工核对天然滞后。与存量关系：run-resilience 域失败分类能力页未覆盖 CLI 合成收尾形态；spec/changes/ 54 个活跃 spec 无承接 proposal（grep synthetic/幻影 零命中，本窗复核）；窗内自进化复核亦未将其裁为 worth_spec（台账 6f9a9e96eb54 status=analyzed，复核完毕不立项）。结论：确定性可修、第五窗开放；本窗零复发属 provider 侧平静非防线生效。
  - 建议：收尾链对「exit_code≠0 且尾部 assistant 为 <synthetic>」的 run 改记 failed/partial，使失败统计与幻影识别不依赖自查信号兜底；两条存量告警（cbfda9c9f490/aad34f3dea9b）比照第三条同族告警的先例人工清账。

- **蒸馏欠账进入第3天，窗末催办告警再落一拍，worth_spec立项仍待接受批次消费（持续）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：两个已归档 spec（evo-impl-worktree-preservation-refs、evo-scenario-exec-tree-isolation）的知识蒸馏欠账进入第 3 天，归档件知识页持续缺位；催办告警 24 小时一拍空转（台账 2 条全部未处置），unrecognized_model 判读修正与台账终局出口两缺口未动。复发敞口：同日 8 例成功已反证拒识为瞬态，下次瞬态拒识仍会被「确定性失败不重试」永久搁置。
  - 证据：告警 ec470e51ad01（knowledge_distill_retry_stale，蒸馏重试台账欠账催办 warning）2026-11-18T16:03 UTC（本地 11-19 00:03 窗末）落账：「欠账超 24 小时未重试（1 条）：evo-impl-worktree-preservation-refs, evo-scenario-exec-tree-isolation（登记 2026-11-17，欠账 2 天）」，与前一拍（11-17T16:04）构成该信号族台账仅有的 2 条且全部 handled=false；.fenix/todo.md 第 461 行对应待办行仍在；两 spec 的蒸馏落库提交窗内零出现（git log 核实）。自进化复核台账 6033534dfc34（蒸馏终局出口+unrecognized_model 瞬态改判条目）窗内被裁 worth_spec=true、status=pending 待接受立项，约 22 小时未消费。
  - 调查评估：在蒸馏车道（knowledge-distill，归档件知识蒸馏）消费两个归档件时持续暴露，重述 2026-11-18#可改进#1（持续），并覆盖 2026-11-17#知识真相源#1 的行动欠账。已核实事实：催办节拍（24 小时一拍共 2 条）、欠账天数、todo 行在档、零补账提交、worth_spec 裁决在档逐一度核。根因同上窗：11-17 00:29 的模型拒识是瞬态（同日同模型蒸馏 8 连成功反证确定性判读），被按确定性终局处理后无重试通道；台账对「决定不重试」的行无终局出口（无放弃登记/无自动勾选/无降频），欠账行每 24 小时催办空转。与存量关系：evo-fix-distill-retry-ledger-auto-close（已合入）范围外明文「不自动重试蒸馏」，缺口恰在其范围外；evo-add-distill-retry-ledger-aging 提供催办节拍本体；本窗自进化车道已裁 worth_spec=true（run evo-1794932384 复核 6 条产出 2 条 worth_spec，另一条为 quality-gates 写侧校验），立项落地后承接建议①②。结论：双缺口确定性可修、承接件已排队待接受批次消费；欠账本身需人工触发一次补账或勾选 todo 行止血。
  - 建议：①自进化车道尽快消费 pending 批次，把「蒸馏终局出口+unrecognized_model 瞬态改判」立项落地（台账 6033534dfc34）；②落地前人工触发一次两 spec 蒸馏补账，或勾选 .fenix/todo.md 第 461 行待办使催办停止空转；③催办告警随立项一并接入终局出口的放弃登记语义。

- **audit疑点13条待人工仲裁积压50天，聚合提醒每日一拍空转且仲裁文件从未创建**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，知识真相源周期体检车道）的 13 条疑点待人工仲裁积压至最长龄期 50 天，人工仲裁文件 .fenix/knowledge_audit_arbitration.json 至今不存在（仲裁决定从未登记过一次）；聚合提醒以每日一拍节奏重复追加 todo 与单行提交，近 8 天即 8 拍——提醒面空转约 50 天零消费，13 条疑点悬置同时使知识真相源的潜在矛盾持续无仲裁出口。
  - 证据：todo.md 2026-11-02 节聚合条目原文「audit 疑点升级待人工（聚合）：13 条待人工仲裁（最长龄期 50 天），请人工按指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note）」；窗末提交 fce861a9a（11-19 00:03「todo: audit 疑点升级待人工（聚合）……最长龄期 50 天」）与前日 3e68e149f（11-18 00:04，49 天）构成每日一拍序列，git log --since=2026-11-10 计同文案提交 8 条；疑点台账 .fenix/knowledge_audit_findings.json 在档且 status=escalated 恰 13 条（suspected 5、exempt 24），全部条目无 decision/arbitration 字段，与仲裁文件不存在互证人工从未消费。
  - 调查评估：在知识体检疑点的仲裁消费面暴露（非本窗新发生，龄期证明长期积压，本窗龄期+1 达 50 天故立条）。已核实事实：聚合提交频率（8 拍/8 天）、仲裁文件缺位、findings 台账 13 条 escalated 且零仲裁字段逐一度核；13 条疑点的逐条内容未展开（属人工仲裁职责，本条只处置提醒面与积压事实）。根因分层：体检车道的疑点升级与聚合提醒按设计工作（每日一拍防遗忘），但人工面 50 天未消费，且提醒对无响应场景无上限升级/降频机制——只会无限重复同一文案。与存量关系：2026-11-07 窗曾有 3 条 contradiction（知识页互相矛盾）转写失败待人工核查同门；本条与幻影告警条目同属「人工面长期未消费的告警/待办积压」形态，但对象是知识治理仲裁待办。结论：提醒噪音量小（每日一条单行提交）但 50 天零消费证明「每日一拍」节奏对长期积压无效，13 条疑点悬置是真实的知识治理缺口。
  - 建议：①人工一次性消费：按 .fenix/knowledge_audit_findings.json 的 13 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后恢复自动复核、聚合提醒即停；②提醒面改造：同指纹聚合提醒超 7 天未消费即降频为每周一拍（或龄期超 30 天冻结重复、仅保留 todo 单条），消除每日一拍的提交噪音。

## 2026-11-20

### 浪费
- **API停滞第十二窗回落至18.6分钟三连降出口条件持续不成立**
  - 自进化：问题不成立 / 建议合理 / — 不需要
  - 影响：本窗三个在跑 run 的 API 停滞（单轮 API 往返等待超 60 秒的记账段）合计 1115.3 秒约 18.6 分钟纯墙钟等待，为十二窗序列 92→370→175.5→210.1→174.0→51.1→78.8→31.7→416.6→68.2→50.7→18.6 的最低位、连续第三窗回落，属有利走势；零失败零金额损失，损失面全在墙钟。
  - 证据：数据摘要第 6 节 3 行 run 级 api-stall 行与 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）回源逐项吻合：code-review-1795017829（夜间全仓代码审查 run，本地 2026-11-19 00:03-02:17，2.22 小时 2213 轮）停滞 7 次合计 610.406 秒、单次最长 131.588 秒；evo-1795018686（自进化复核 run）1 次 275.68 秒；evo-1795025603 3 次 229.2 秒，合计 1115.286 秒；车道级日汇总行（按车道×日累计的停滞记账）code-review 610.4 秒 1 run、evolution 504.9 秒 2 run 与逐 run 相加精确自洽，均低于 30 分钟预算线；api_round_stall_escalated（单轮停滞超 300 秒的升级信号）窗内日志零出现与之吻合；夜审 run 成本 107.02 美元与前三晚 103.6/113.5/115.3 基线持平，模型均 glm-5.3-flash；摘要「在跑无终态 1」即出窗前新起的 code-review-1795104099（本地 2026-11-20 00:01:39），为正常夜间审查起点、非滞留残留。
  - 调查评估：核实：三 run 终态计量与摘要、车道日汇总三方对账一致，跨窗单次入账无重复。归因：停滞根因沿用多假说并存口径（网关排队、长上下文、本地网络、provider 限流），本窗无新增归因证据，不预设单因。与存量关系：检测、记账、车道日汇总、预算信号四层链（evo-add-lane-stall-daily-budget-accounting 交付）连续在账生效；cost-observability 域 api-stall-observability 能力页现行文本仍为「观测纯读侧不干预」（本窗复核域导航页确认），无重复立项对象；出口试验按 2026-11-14#浪费#2 修正口径（停滞合计连续回升两窗才动）持续不成立。结论：三连降至序列最低位（18.6 低于此前最低 31.7），观察链条闭合，本条作走势留痕并构成 2026-11-19#浪费#1 与 2026-11-17#浪费#1 的闭环依据。
  - 建议：维持触发口径与纯读侧不干预约定不动，零代码动作；顺带推动 evo-add-lane-stall-daily-budget-accounting 归档收尾（已生效交付滞留活跃区，按每日滞留盘点口径 49 个终态未归档属阈值排水设计内，归档完成后其规则才入知识真相源）。

### 可改进
- **蒸馏欠账升级major接受批次空转14草稿滞留（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：两个归档 spec 的知识蒸馏（归档件提炼知识页的车道）欠账满 3 天并在窗末升级 major 告警仍零补账；同源地自进化接受闸门（worth_spec 条目的草稿等用户在设置页点「同意」才物化为 SPEC 的人工环节）已空转 3 天，14 条 worth_spec（复核判定值得立项的条目）草稿滞留队列、最老约 3 天，含两条可闭环既有缺口的承接种子，属持续恶化。
  - 证据：告警 aae995bcdf2b（knowledge_distill_retry_stale 蒸馏重试欠账信号窗末一拍，2026-11-19T16:01 UTC 原文「欠账超 24 小时未重试（1 条）：evo-impl-worktree-preservation-refs, evo-scenario-exec-tree-isolation（登记 2026-11-17，欠账 3 天）；欠账已超 3 天 未处置，升级为 major」，handled=false，同族前两拍 6e387534fa53 与 ec470e51ad01 同未处置）；.fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-11-20；todo.md 蒸馏补账待办行（11-19 窗引用为第 461 行）仍未勾选；两欠账 spec 自 11-17 失败留痕提交后零补账提交。接受面：.fenix/evolution/items.jsonl（自进化条目台账）14 条 status=pending，最老 13dbc65e1557 登记 2026-11-16T16:57 UTC（本地 11-17 00:57，约 3.0 天）；承接种子 6033534dfc34（蒸馏「决定不重试」行无终局出口缺口修复）与 deb14643f2be（quality-gates.json 写侧校验，同 11-18#失误#1 的承接）滞留约 2 天；另有 2b343adf6c0c（merge-back 空转，用户已标值得立项）、4a6939ce81bf（蒸馏统计面假失败承接，其「下窗核对失败计数归零」验证项本窗实测通过：摘要失败 run 数为 0）、f0ec16490cea（本窗新增，API 停滞缺请求体积字段）；.fenix/evolution/drafts/ 实测 14 个草稿目录、每目录 proposal.md/design.md/tasks.md/specs 四件齐全；最后接受批次为本地 2026-11-16 23:00-23:01 的 15 条 spec: evo-* 提交（git log 实证），至窗末空转整 3 天；本窗两个自进化分析 run 日志自述「接受 0」（落地完成行：条目 5 加条目 4，草稿 1，接受 0，失败 0）。
  - 调查评估：核实：告警原文、重试状态文件、todo 待办行、git log、条目台账、草稿目录六处只读回源，欠账升级与接受停摆双双实锤，且本窗两个分析 run 复核 9 条条目仅新增 1 条 pending、零接受。根因：接受是设计内人工闸门——self-evolution 域能力页明文「立项默认等用户点『同意』，打开自动接受后才由框架闭环到流水线」且「auto_accept 开关为假（含配置缺失）时保持 pending 等待用户决定」，停摆直接原因是 11-16 晚之后人工审批未再发生，非调度故障（此前「接受批次调度缺失」假说被该规则证伪，不采信）；蒸馏欠账同样需人工补账或勾选台账行，自动面仅按 24 小时节拍催办并按约升级 major。与存量关系：老化催办机制（evo-add-distill-retry-ledger-aging 交付）工作正常且升级节拍符合设计；「不重试终局出口」缺口已有 6033534dfc34 种子承接但滞留待批，与存量规则不重复。结论：合并重述 2026-11-19#可改进#2、2026-11-18#可改进#1 及 2026-11-17#知识真相源#1 的更正后实质（恶化），两条线同源于人工闭环面未动作。
  - 建议：①在 dashboard 设置页「自进化」页签对 14 条 pending 批量裁决（逐条同意或拒绝），优先放行 6033534dfc34 与 deb14643f2be 两条承接种子；若信任自动闭环可打开 self_evolution.auto_accept 配置根除排队；②人工触发一次两 spec 蒸馏补账或勾选 todo 蒸馏待办行，止住 major 告警逐日升级；③顺带人工清账 dfc9977c57cb（merge-back 误报重启建议的残余告警，同族 d8ef701ddc92 已清）。

- **知识体检疑点积压至51天仲裁文件仍未创建（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）发现的 13 条待人工仲裁疑点积压至 51 天（上窗 50 天），仲裁登记文件至今未创建，每日一拍聚合提醒持续空转，属持续恶化的人工闭环欠账。
  - 证据：窗末成对提交 86462796a（todo: audit 疑点升级待人工（聚合）：13 条待人工仲裁（最长龄期 51 天））与 c17ba4595（knowledge: log audit 体检留痕）于本地 2026-11-20 00:01 落库；上一拍 fce861a9a 为 50 天版，逐日加一的提醒序列完整；.fenix/knowledge_audit_arbitration.json 实测不存在（该文件为仲裁登记文件，人工按 fingerprint/decision/decided_at/note 逐条登记后框架检查点自动消费、聚合提醒即停）。
  - 调查评估：核实：提醒提交序列与仲裁文件存在性两处只读回源，积压持续、登记通道零进展。根因：仲裁动作只能由人工按指纹逐条登记（框架仅负责每日聚合提醒与龄期计数），自首条提醒以来用户侧未执行，属人工闭环缺失非框架缺陷。与存量关系：体检与聚合提醒机制本身工作正常（提醒逐日落库、龄期计数准确），闭环判定不成立、龄期加一天。结论：51 天欠账继续挂账，第 52 天提醒已在途。
  - 建议：①用户一次性按 .fenix/knowledge_audit_findings.json 的 13 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架自动消费后提醒即停；②采纳前窗建议把同指纹超 7 天未消费的聚合提醒降频为每周一拍，消除每日一拍的提交噪音。

- **归档spec冻结告警两条滞留critical无清账（恶化）**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：两条已归档 spec 的冻结类告警（spec 归档后其关联告警未联动闭合而滞留老化面）已满约 3 天无人清账，其中已升级 critical，较上窗登记时的「近一天」显著恶化，且归档与撤销终态的告警联动闭合缺口仍无承接。
  - 证据：告警 60b032af99b0（2026-11-16T16:43 UTC）与 b1b142eb677a（11-16T20:43 UTC）为归档 spec 的 frozen 类告警，handled=false 至本窗窗末满约 3 天（11-18 窗登记时龄期仅近一天）；git log 自 11-17 起无 admin_monitor 告警联动相关改动；admin-ops 域已有「SPEC 软删除联动关闭关联告警」能力（域导航页在案），归档与撤销终态不在其覆盖列。
  - 调查评估：核实：告警台账龄期与修复面代码只读回源，滞留持续、缺口未修。根因：告警生命周期联动只覆盖软删除终态，归档与撤销终态迁移不触发关联告警闭合，aging 升级面前也无终态核验，滞留告警沿老化阶梯升级至 critical。与存量关系：软删除联动为既有能力，扩展到归档与撤销终态属既有模式边界补全非新能力；前窗已登记、本窗零进展。结论：重述（恶化），龄期近一天到约 3 天。
  - 建议：①把软删除联动模式扩展到归档与撤销终态（spec 终态迁移时联动关闭关联 pending 与 aging 告警），或在 aging 升级前核验关联 spec 是否已终态、终态即静默闭合留痕；②两条存量告警人工清账，止住 critical 空挂。

## 2026-11-21

### 浪费
- **API停滞回升至63分钟，code-review车道首破30分钟预算线**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 10 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）3789.3 秒约 63.2 分钟纯墙钟等待，为十三窗序列 92→370→175.5→210.1→174.0→51.1→78.8→31.7→416.6→68.2→50.7→18.6→63.2 的回升第一窗（18.6 为上窗回顾留痕值）；重灾区是夜间全仓代码审查 run 单 run 停滞 41.1 分钟、占其 3.8 小时时长的 18%。零失败零金额损失，损失面全在墙钟。
  - 证据：车道停滞预算告警 a61ce1ab10e6（lane_stall_daily_budget，code-review 车道当日累计超阈值的首条信号）创建于 11-19T19:51Z、severity=info、handled=False，原文自带口径「当日累计 2463s 超阈值 30 分钟……停滞已被编排层吸收、属墙钟税非报废」；run 档案回源逐项吻合：code-review-1795104099（夜间全仓审查 run）终态 run_metrics 记 26 次停滞/最长 182.0 秒、code-fix-1795125181 记 2 次/最长 226.5 秒、admin-fenix-harness-1795130729 记 1 次/66.9 秒；四车道合计由摘要逐 run 行精确自洽（code-fix 6 run 1052.8 秒、evolution 2 run 206.3 秒、administrator 1 run 66.9 秒、code-review 1 run 2463.3 秒）。
  - 调查评估：核实：合计 3789.3 秒由摘要 10 行逐 run 行相加重算吻合，抽 3 档案终态指标逐项核对一致；单轮超 300 秒升级线的 run 为零（全窗最长 226.5 秒），api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现与之吻合。新事实是车道预算信号首次真实触发——code-review 车道 41.1 分钟越过 30 分钟预算线，该记账与告警面出自已 pushed 的 evo-add-lane-stall-daily-budget-accounting（该 spec 仍滞留活跃区未归档，上窗已建议收尾）。根因未定、多假说并存（网关排队/长上下文/本地网络/provider 限流，既有留痕口径），告警自述 provider 拥塞候选、只荐观察。编排层救回痕迹仅 1 条：code-fix-1795122037 因连接故障从 glm-5.3-flash 换道 deepseek-flash 后照常收尾，属候选环 failover 按设计工作。初筛离群 run code-fix-1795125181（2305 秒为组中位 662 秒的 3.5 倍）经查收尾自述为双后台验证套件（定向 pytest 2383 项+前端 node 471 项）的合法工作时长、停滞仅占 358 秒，非浪费。另核实本窗唯一一次计划重启（11-19T22:50Z 陈旧自愈）排水 0 秒、零在飞被杀，系多窗「重启杀 run」后首次干净重启。结论：回升第一窗，按 2026-11-14 修正口径（连续回升两窗才动）出口试验条件未成立，留痕即可。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径；推动 evo-add-lane-stall-daily-budget-accounting 归档收尾（已生效交付滞留活跃区第二窗）；下窗若再回升即按 run_metrics 的 model 字段出模型对照报告。

### 失误
- （当日无）

### 可改进
- **蒸馏欠账第4天major再落，接受批次空转4天14草稿滞留**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：两个已归档 spec 的知识蒸馏（归档件提炼知识页的车道）欠账进入第 4 天且窗末催办升级 major 仍零补账，归档件知识页持续缺位；同源的自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 4 天无接受批次，14 条草稿滞留队列、最老约 4 天，含两条可闭环既有缺口的承接种子。
  - 证据：告警 38e1a8c719e6（knowledge_distill_retry_stale 蒸馏重试欠账信号窗末一拍，11-20T16:02Z 即本地 11-21 00:02）原文「欠账 4 天、升级为 major」，与前三拍（aae995bcdf2b 等）全部 handled=false；.fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-11-21；.fenix/evolution/items.jsonl 实测 pending 恰 14 条、最老 11-16T16:57Z，drafts 目录 14 个，与上窗完全相同即零消费；两欠账 spec（evo-impl-worktree-preservation-refs、evo-scenario-exec-tree-isolation）窗内零补账提交。
  - 调查评估：核实：催办节拍、重试状态文件、条目台账、drafts 目录四处只读回源，欠账升级与接受停摆双双实锤，且队列纹丝未动（最老条目时间戳与上窗逐字相同）。根因同前两窗：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；蒸馏欠账同样需人工补账或勾选台账行，自动面仅按 24 小时节拍催办并逐日升级。与存量关系：催办与升级机制（evo-add-distill-retry-ledger-aging）按设计工作；「决定不重试行无终局出口」缺口有 6033534dfc34 种子承接、quality-gates 写侧校验缺口有 deb14643f2be 种子承接，双双滞留队列，quality-gates 本窗零复发但缺口未修。结论：合并重述（恶化），两条线同源于人工闭环面未动作。
  - 建议：在 dashboard 设置页自进化页签对 14 条 pending 批量裁决（逐条同意或拒绝，优先放行 6033534dfc34 与 deb14643f2be 两条种子），或打开 self_evolution.auto_accept 根除排队；人工触发一次两 spec 蒸馏补账或勾选 todo 蒸馏待办行，止住 major 告警逐日升级。

- **知识体检疑点积压至52天仲裁文件仍未创建（恶化）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）发现的 13 条待人工仲裁疑点积压至 52 天，仲裁登记文件至今未创建，每日一拍聚合提醒持续空转，属持续恶化的人工闭环欠账。
  - 证据：窗末成对提交 b8211c7f3（todo 聚合提醒「13 条待人工仲裁（最长龄期 52 天）」）与 65602e716（体检留痕）于本地 11-21 00:02 落库；上一拍 86462796a 为 51 天版，逐日加一的提醒序列完整；.fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记仲裁决定、框架检查点自动消费的文件）实测不存在。
  - 调查评估：核实：提醒提交序列与仲裁文件存在性两处只读回源，积压持续、登记通道零进展。根因：仲裁动作只能由人工按指纹逐条登记（框架仅负责每日聚合提醒与龄期计数），用户侧长期未执行，属人工闭环缺失非框架缺陷。与存量关系：体检与聚合提醒机制本身工作正常；前窗已登记的「同指纹超 7 天未消费降频为每周一拍」提醒面改造建议未承接。结论：52 天欠账继续挂账，第 53 天提醒已在途。
  - 建议：用户一次性按 .fenix/knowledge_audit_findings.json 的 13 条 escalated 指纹登记仲裁决定，框架自动消费后提醒即停；同指纹超 7 天未消费的聚合提醒降频为每周一拍，消除每日提交噪音。

- **归档spec冻结告警两条滞留约4天critical无清账（恶化）**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：两条已归档 spec 的冻结类告警（spec 归档后其关联告警未联动闭合而滞留老化面）已满约 4 天无人清账，其中已升级 critical，人工面持续挂无效待办；归档与撤销终态的告警联动闭合缺口仍无承接。
  - 证据：告警 60b032af99b0（处置告警老化升级 warning，pending 超 120 分钟未人工处置时落账，11-16T16:43Z）与 b1b142eb677a（同族 aging critical，11-16T20:43Z），对象均为已归档的重复立项 spec evo-fix-self-review-window-gap，handled=false 至窗末约 4 天；admin-ops 域「SPEC 软删除联动关闭关联告警」能力（add-spec-softdelete-alert-linkage 交付）只覆盖软删除终态，归档与撤销不在覆盖列。
  - 调查评估：核实：两告警台账龄期与联动面覆盖范围只读回源，滞留持续、缺口未修。根因：告警生命周期联动只覆盖软删除终态，归档与撤销终态迁移不触发关联告警闭合，aging 升级器（pending 超时逐级加码的升级器）只看 pending 时长、不核验关联 spec 是否已终态。与存量关系：软删除联动为既有能力模式，扩展到归档与撤销属边界补全非新能力；前两窗已登记、本窗零进展。结论：重述（恶化），龄期约 3 天到约 4 天。
  - 建议：把软删除联动模式扩展到归档与撤销终态（spec 终态迁移时联动关闭关联 pending 与 aging 告警），或在 aging 升级前核验关联 spec 已终态即静默闭合留痕；两条存量告警人工清账。

## 2026-11-22

### 浪费
- **API停滞第十四窗回落至38.3分钟，出口条件持续不成立**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：窗口内 10 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）2297.5 秒约 38.3 分钟纯墙钟等待，为十四窗序列 92→370→175.5→210.1→174.0→51.1→78.8→31.7→416.6→68.2→50.7→18.6→63.2→38.3 的回落窗；零失败零金额损失，三车道日累计全部低于 30 分钟预算线、零预算告警。
  - 证据：数据摘要第 6 节车道级日汇总三行相加：code-fix 1150.0s/7run、code-review 421.6s/1run、evolution 725.9s/2run＝2297.5s；抽 code-fix-1795242082（code-review 台账修复 run）终态 run_metrics 原值核对吻合（daemon 日志 2026-11-21T06:43:06Z run metrics 行：latency_stalls=2、latency_max=128.713、stall 合计 254.826）；本窗唯一单轮超 300 秒升级线的样本为 evo-1795191422（自进化复核 run）max=347.5s、终态 success（档案 result 行收尾 $9.04），api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现属 success 豁免面的设计内沉默；窗内 lane_stall_daily_budget（车道停滞日累计超阈值信号）零出现。
  - 调查评估：核实：合计按摘要逐 run 行相加重算，抽 1 档案终态指标逐项吻合，唯一超线样本的终态与豁免面核对一致；两窗合计 63.2+38.3=101.5 分钟未越过 150 分钟对照线。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，既有留痕），不预设。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting 交付）持续在账生效；出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）本窗不成立——上窗 63.2 为回升第一窗、本窗即回落。另发现上窗越线的存量告警 a61ce1ab10e6（code-review 车道预算越线 info，11-19 创建）仍 handled=False 挂账，其越线窗口已翻页、留账只添提醒噪音。结论：有利走势留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；顺带人工清账 a61ce1ab10e6 这条已过时的 info 告警。

### 失误
- （当日无）

### 可改进
- **夜审79文件零覆盖仍记成功，覆盖对账门缺失**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：11-21 夜间全仓代码审查 run 跑 2.08 小时、花费 109.79 美元，但审查范围 362 个文件中 79 个（21.8%）无任何审查产出，当轮审查价值缩水约两成；run 被记 success、零告警，覆盖缺口只能靠次夜全量审查兜底（延迟约 24 小时），且当轮未安排任何续审。复发敞口=每次父 run 提前收工或批次静默失败都再现两成级缺口且不可见。
  - 证据：审查清单 manifest-code-review-1795190463.json 记 scope 362 文件；.fenix/code-review/ 下 34 个分片（out-*-bNN.jsonl，批内直写落盘的审查产物）合计仅覆盖 283 文件、差集 79；对照前夜 code-review-1795104099（同 scope 362、43 分片、覆盖 360、缺口 2 即 0.6%）证本窗为异常。run 结果行自述「b39 已派出。在飞 3 个（b32/b38/b39）」——父 run 带 3 个在飞批次收工（stop_reason=end_turn），stderr 记 CLI 在最后一轮 10 分钟后停止后台批次（subagent 审查批次 b38（5 文件）/b39（8 文件））；实测 b32 分片仅 1 文件、b38 4/5、b39 2/8，批号 b8/b11/b14/b15/b18 零分片；次夜 manifest-code-review-1795277035.json 的 redispatch_of=None 即无续审挂接。
  - 调查评估：核实：覆盖差集由 manifest scope 与 34 个分片逐文件对账重算得出，前夜基线同法对照；3 个在飞批次与 5 个零分片批号从分片清单与结果行原文核实。根因分层：在飞 3 批次被停是父 run「派完即收」与 CLI 10 分钟后台宽限的形态碰撞；而占大头的 5 个零分片批号（合计约 64 文件）根因未定、假说并存——子代理静默死亡零产物、Task 派发失败未留痕、或父 run 批次计划结构性偏短（前夜同 scope 需 43 批、本夜仅派到 b39），证据不足不裁决。机制缺口确定：success 终态的审查 run 不做 scope↔分片覆盖对账，code-review-lane 域现行能力页的分片直写落盘、进度聚合、停滞看门狗、限流终局续跑与 writeoff 锚续审均不以「干净收尾但覆盖不全」为触发面。与存量关系：2026-11-12 窗建议的即时 redispatch 针对排水硬杀触发面，本窗是无打断的干净收尾形态，属新缺口非重复。结论：对账门缺口确定性可修，当轮实损约两成覆盖。
  - 建议：审查收尾聚合以 manifest scope 为单源做覆盖对账：缺口超阈值（如 2%）即不记纯 success——改记 partial 并武装 redispatch 续审（复用既有 redispatch_of/writeoff 锚机制）或在台账显式登记未覆盖文件清单；同时对「批次号已消耗但零分片」形态补派发侧留痕（Task 派发失败与子代理零产物落事件行），使下例根因可裁决。

- **散件WIP核销只覆盖基线信号，裁决后3条链上告警悬置**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：用户已裁决主树 16+4 个滞留文件全量提交（提交 e62a0200a，11-21 11:18），工作树转净、两条基线信号已自动核销，但第 11 度人工升级告警与第 12 度处置链两条共 3 条告警仍 pending，将持续挂超期提醒面并沿老化阶梯升级；复发敞口=每次同类事件都以「基线核销、链上悬置」收尾，链上告警靠人工逐条清账。
  - 证据：提交 e62a0200a（20 文件：16 modified+4 untracked，提交说明自载指纹 b2409791a7c421ad 与用户裁决全量提交）；daemon 日志 2026-11-21T03:18:57Z「maintree_stray_wip_stale: 认领核销 1 条已写回（指纹文件集全部入库且集合 clean）」——距提交仅 16 秒；当前主树 git status 零输出（零脏零 untracked）；核销实现 core/worktree_manager/stray_wip.py:829-831 按 kind==SIGNAL 过滤候选——升级（kind=escalation）与处置（kind=disposition）条目设计上不在核销面；告警台账 4cfe4cd1b14d（第 11 度人工升级告警，11-19T23:31Z）、f65493462940（第 12 度处置中标记）、aa6b451d461d（第 12 度复发再告警）三条 handled=False，数据摘要超 24h 提醒面仍载 4cfe4cd1b14d（已登记 40.5 小时）。
  - 调查评估：核实：提交内容（git show 20 文件与说明）、核销日志时刻、代码过滤面、三条告警 handled 状态逐一度核。根因：认领核销机制（evo-add-stray-wip-claim-reconcile 交付）的署名互斥条款刻意把人工处置轮排除在自动核销外（防误核销吞掉真问题，保守侧正确）；但本形态下升级告警的推荐菜单（16 文件归宿三选一）已因全量提交失去对象，「指纹文件集全部入库+集合 clean」的机械判据同样成立，链上条目却不跟进，形成「问题已解、告警不灭」。与存量关系：stray-wip-claim-reconcile 能力页只载基线信号核销语义；与归档 spec 冻结告警不联动闭合条目同属「告警生命周期与终态无联动」家族，但触发面（认领核销命中）不同、不重复。结论：单次代价 3 条告警人工清账，机制缺口确定性可修、小改。
  - 建议：认领核销命中时对同指纹的 escalation/disposition 链上条目做联动收口或注记（resolve_note 带覆盖提交 SHA、保留人工追认位）；短期人工把 3 条告警按先例清账（handled=true 并注记指向提交 e62a0200a）。

- **蒸馏欠账第5天major再落，接受批次空转5天队列涨至16条**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：两个已归档 spec 的知识蒸馏（归档件提炼知识页的车道）欠账进入第 5 天（登记 11-17）零补账，窗末第 5 拍 major 催办告警落账；同源的自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 5 天无接受批次，pending 队列从 14 条涨至 16 条、两条可闭环既有缺口的承接种子继续滞留，属持续恶化。
  - 证据：告警 cfe4d03e869a（knowledge_distill_retry_stale 蒸馏重试欠账催办信号第 5 拍，2026-11-21T16:04Z=本地 11-22 00:04）与前一拍 38e1a8c719e6 均 handled=false；.fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-11-22；.fenix/evolution/items.jsonl 实测 pending 恰 16 条（上窗 14）、最老 13dbc65e1557 登记 2026-11-16T16:57Z，drafts 目录 16 个；新增 2 条系 11-21 自省条目自动登记（5ae00be13f08「知识体检疑点积压至52天」与 1db75a2d7775「timelib守卫主树连红4天半」，登记于本地 11-21 00:47），其中 timelib 一条当天已被 code-fix 批次修复（提交 4fec3994c）致其 pending 语义过时；两欠账 spec 窗内零补账提交。
  - 调查评估：核实：催办节拍（第 5 拍）、重试状态文件、pending/drafts 计数 14→16、新增条目来源与时刻逐一度核。根因同前三窗：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），蒸馏欠账需人工补账或勾选台账行，自动面仅按 24 小时节拍催办并维持 major。与存量关系：6033534dfc34（蒸馏「决定不重试」行终局出口+unrecognized_model 瞬态改判）与 deb14643f2be（quality-gates.json 写侧校验）两条承接种子仍在队列滞留；队列反向增长证明纯提醒无法收敛。结论：合并重述（恶化），新增事实是队列 14→16 与登记条目本身过时（timelib 已修）。
  - 建议：在 dashboard 设置页自进化页签对 16 条 pending 批量裁决（逐条同意或拒绝，优先放行 6033534dfc34 与 deb14643f2be 两条种子），或打开 self_evolution.auto_accept 根除排队；人工触发一次两 spec 蒸馏补账或勾选台账行；已被修复兑现的条目（timelib 守卫）裁决时直接拒绝以免空转立项。

- **知识体检疑点积压至53天，仲裁文件仍未创建（恶化）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）发现的 13 条待人工仲裁疑点积压至 53 天，仲裁登记文件至今不存在，每日一拍聚合提醒继续空转并在窗末落库第 53 拍，属持续恶化的人工闭环欠账。
  - 证据：成对提交 443333304（todo 聚合提醒「13 条待人工仲裁（最长龄期 53 天）」）与 b2b4a0064（体检留痕）于本地 2026-11-22 00:04 落库；上一拍 b8211c7f3 为 52 天版，逐日加一的提醒序列完整；.fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费的仲裁文件）实测不存在。
  - 调查评估：核实：提醒提交序列与仲裁文件存在性两处只读回源，积压持续、登记通道零进展。根因：仲裁动作只能由人工按指纹逐条登记（框架仅负责每日聚合提醒与龄期计数），用户侧长期未执行，属人工闭环缺失非框架缺陷。与存量关系：体检与聚合提醒机制本身工作正常（提醒逐日落库、龄期计数准确）；「同指纹超 7 天未消费降频为每周一拍」的提醒面改造建议连续四窗未承接。结论：53 天欠账继续挂账，构成提醒面提交噪音与知识矛盾悬置双重成本，第 54 拍已在途。
  - 建议：用户一次性按 .fenix/knowledge_audit_findings.json 的 13 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架自动消费后提醒即停；或采纳降频改造建议（同指纹超 7 天未消费降为每周一拍）消除每日提交噪音。

- **归档spec冻结告警两条滞留约5天critical无清账（恶化）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：两条已归档 spec 的冻结类告警（spec 归档后其关联告警未联动闭合而滞留老化面）已满约 5 天无人清账，其中一条已升级 critical，人工面持续挂无效待办；归档与撤销终态的告警联动闭合缺口连续第四窗无承接。
  - 证据：告警 60b032af99b0（处置告警老化升级 warning，pending 超 120 分钟未人工处置时落账，11-16T16:43Z）与 b1b142eb677a（同族 aging critical，11-16T20:43Z），对象均为已归档的重复立项 spec evo-fix-self-review-window-gap，handled=false 至窗末约 5 天（4d23h/4d19h）；admin-ops 域「SPEC 软删除联动关闭关联告警」能力（add-spec-softdelete-alert-linkage 交付）只覆盖软删除终态，归档与撤销不在覆盖列。
  - 调查评估：核实：两告警台账 handled=false、龄期、联动面覆盖范围只读回源，滞留持续、缺口未修。根因：告警生命周期联动只覆盖软删除终态，归档与撤销终态迁移不触发关联告警闭合，aging 升级器（pending 超时逐级加码的升级器）只看 pending 时长、不核验关联 spec 是否已终态。与存量关系：软删除联动为既有能力模式，扩展到归档与撤销属边界补全非新能力；前三窗已登记、本窗零进展。结论：重述（恶化），龄期约 4 天到约 5 天。
  - 建议：把软删除联动模式扩展到归档与撤销终态（spec 终态迁移时联动关闭关联 pending 与 aging 告警），或 aging 升级前核验关联 spec 已终态即静默闭合留痕；两条存量告警人工清账。

## 2026-11-23

### 浪费
- **API停滞第15窗回升至76.8分钟，code-fix车道首破预算线告警落账**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：窗口内 19 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）4609.6 秒约 76.8 分钟纯墙钟等待，为十五窗序列 92→370→175.5→210.1→174.0→51.1→78.8→31.7→416.6→68.2→50.7→18.6→63.2→38.3→76.8 的回升第一窗；code-fix 车道当日累计 3477.2 秒（16 run）首破 30 分钟预算线并落账首条该车道预算告警。零失败零金额损失，损失面全在墙钟。
  - 证据：数据摘要第 6 节车道级日汇总三行相加：code-fix 3477.2s/16run、code-review 323.2s/1run、evolution 809.2s/2run＝4609.6s；车道停滞日预算告警 87034aec1b26（code-fix 车道当日累计超 30 分钟阈值信号）2026-11-22T06:24 落账时记 total=1844s（超线即落、每日至多一条，窗末累计已涨至 3477.2s），severity=info、handled=False；上窗越线的同类告警 a61ce1ab10e6（code-review 车道 11-19 预算越线 info）仍 handled=False 挂账；单轮超 300 秒升级线的样本为零（全窗最长 257.6s），api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现。初筛 4 个 cost 离群 run（code-fix-1795286645 等，10.8-13.8 美元 vs 组中位 2.13）经查收尾自述为大批次台账修复（单 run 修 33 条/24 条发现），属工作量驱动的合理离群非浪费。
  - 调查评估：在 code-fix 台账修复密集批次（16 run）与夜间审查/evo 车道暴露。核实：合计按摘要逐车道行相加重算，告警 87034aec1b26 的落账行与去重键（lane+date）在 daemon 日志逐字核对，全窗最长单轮 257.6s 低于 300 秒升级线故零升级信号两相吻合。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），不预设。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting 交付）持续生效且本窗第二车道（code-fix）首次触发，机制按设计工作；该 spec 全勾仍滞留 spec/changes/ 活跃区未归档（现行 54 个活跃 spec 含此件）。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 38.3 为回落、本窗 76.8 是回升第一窗，条件不成立。结论：回升留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；人工清账两条已过时的 info 级预算告警（a61ce1ab10e6 与 87034aec1b26，越线窗口均已翻页、留账只添提醒噪音）；顺带推动 evo-add-lane-stall-daily-budget-accounting 归档收尾（已生效交付滞留活跃区又一窗）。

### 失误
- （当日无）

### 可改进
- **蒸馏欠账第6天major再落，接受批次空转6天队列涨至18条（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：两个已归档 spec 的知识蒸馏（归档件提炼知识页的车道）欠账进入第 6 天零补账，窗末第 6 拍 major 催办告警落账；同源的自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 6 天无接受批次，pending 队列从 16 条涨至 18 条，含蒸馏终局出口与 quality-gates 写侧校验两条承接种子继续滞留，属持续恶化。
  - 证据：告警 560e6c4e8bcf（knowledge_distill_retry_stale 蒸馏重试欠账催办信号第 6 拍）2026-11-22T16:00Z 原文「欠账超 24 小时未重试（1 条）：evo-impl-worktree-preservation-refs, evo-scenario-exec-tree-isolation（登记 2026-11-17，欠账 6 天）；升级为 major」，与前五拍全部 handled=false；.fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-11-23；.fenix/evolution/items.jsonl 实测 pending 恰 18 条（上窗 16）、最老 13dbc65e1557 登记 2026-11-16T16:57Z 与上窗记录逐字相同即零消费；窗内 spec/knowledge/ 仅 3 条提交（体检留痕与 _inbox 投递），两欠账 spec 零补账提交。
  - 调查评估：核实：催办节拍（第 6 拍）、重试状态文件、pending/drafts 计数 16→18、最老条目时间戳、零补账提交逐一度核。根因同前三窗：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），蒸馏欠账需人工补账或勾选台账行，自动面仅按 24 小时节拍催办并维持 major。与存量关系：6033534dfc34（蒸馏「决定不重试」行终局出口+unrecognized_model 瞬态改判）与 deb14643f2be（quality-gates.json 写侧校验）两条承接种子仍在队列；quality-gates 形态漂移本窗零复发但缺口未修。结论：合并重述（恶化），新增事实是队列 16→18、欠账升至第 6 天。
  - 建议：在 dashboard 设置页自进化页签对 18 条 pending 批量裁决（逐条同意或拒绝，优先放行 6033534dfc34 与 deb14643f2be 两条种子），或打开 self_evolution.auto_accept 根除排队；人工触发一次两 spec 蒸馏补账或勾选 todo 台账行，止住 major 告警逐日升级。

- **audit疑点积压至54天，第54拍提醒落库仲裁文件仍未创建（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）发现的 13 条待人工仲裁疑点积压至 54 天，仲裁登记文件至今不存在，每日一拍聚合提醒继续空转并在窗末落库第 54 拍，属持续恶化的人工闭环欠账。
  - 证据：窗末成对提交 3e3731fd3（todo 聚合提醒「13 条待人工仲裁（最长龄期 54 天）」）与 51cd66cb1（体检留痕）于本地 11-23 00:00 落库；上一拍 443333304 为 53 天版，逐日加一的提醒序列完整；.fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费的仲裁文件）实测不存在；.fenix/knowledge_audit_findings.json 实测 status=escalated 恰 13 条（另有 suspected 5、exempt 24），与提醒文案吻合。
  - 调查评估：核实：提醒提交序列与仲裁文件存在性、findings 台账 13 条 escalated 只读回源，积压持续、登记通道零进展。根因：仲裁动作只能由人工按指纹逐条登记（框架仅负责每日聚合提醒与龄期计数），用户侧长期未执行，属人工闭环缺失非框架缺陷。与存量关系：体检与聚合提醒机制本身工作正常；「同指纹超 7 天未消费降频为每周一拍」的提醒面改造建议连续五窗未承接。结论：54 天欠账继续挂账，构成提醒面提交噪音与知识矛盾悬置双重成本，第 55 拍已在途。
  - 建议：用户一次性按 .fenix/knowledge_audit_findings.json 的 13 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架自动消费后提醒即停；或采纳降频改造建议（同指纹超 7 天未消费降为每周一拍）消除每日提交噪音。

- **归档spec冻结告警两条滞留约6天critical无清账（恶化）**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：两条已归档 spec 的冻结类告警（spec 归档后其关联告警未联动闭合而滞留老化面）已满约 6 天无人清账，其中一条已升级 critical，人工面持续挂无效待办；归档与撤销终态的告警联动闭合缺口连续第五窗无承接。
  - 证据：告警 60b032af99b0（处置告警老化升级 warning，pending 超 120 分钟未人工处置时落账，2026-11-16T16:43Z）与 b1b142eb677a（同族 aging critical，11-16T20:43Z），对象均为已归档的重复立项 spec evo-fix-self-review-window-gap，handled=false 至窗末约 6.1/5.8 天；admin-ops 域「SPEC 软删除联动关闭关联告警」能力（add-spec-softdelete-alert-linkage 交付）只覆盖软删除终态，归档与撤销不在覆盖列；窗内无任何联动面代码改动（本窗 core 提交为 code-review 台账修复与自省删除禁令，均不触及）。
  - 调查评估：核实：两告警台账 handled=false、龄期、联动面覆盖范围只读回源，滞留持续、缺口未修。根因：告警生命周期联动只覆盖软删除终态，归档与撤销终态迁移不触发关联告警闭合，aging 升级器（pending 超时逐级加码的升级器）只看 pending 时长、不核验关联 spec 是否已终态。与存量关系：软删除联动为既有能力模式，扩展到归档与撤销属边界补全非新能力；前四窗已登记、本窗零进展。结论：重述（恶化），龄期约 5 天到约 6 天，critical 空挂时长继续累积。
  - 建议：把软删除联动模式扩展到归档与撤销终态（spec 终态迁移时联动关闭关联 pending 与 aging 告警），或 aging 升级前核验关联 spec 已终态即静默闭合留痕；两条存量告警人工清账。

- **幻影成功两条告警已人工清账，收尾分类缺口仍未修**
  - 自进化：问题不成立 / 建议不合理 / — 不需要
  - 影响：死于 429 限流（上游请求过量拒绝）的 run 仍会被收尾链按结果行存在记成 success（幻影成功，污染失败统计的分类缺口）——两条挂账 8 天的自查告警已于窗内由人工批量清账（提醒面空转止住），但分类写点缺口连续第九窗未修；窗内零 429 事件、零新实例，本窗零复发属 provider 平静非防线生效。
  - 证据：告警 cbfda9c9f490 与 aad34f3dea9b（self_review_phantom_failure 自查信号，分别指向裁决复核 run planner-judge-windows-native-support-1794499508-a1 与 1794503523-a1）实测 handled=true、handled_at=2026-11-22T03:58（同秒与散件 WIP 告警 4cfe4cd1b14d 成批人工清账）；窗内 API 429 类事件精确检索为 0 条（连续第九窗零复发）；缺口面复核：core/agent_runner/runner.py:632 一带的 synthetic 判别仅覆盖「Request timed out」单轮超时通道（evo-code-fix-api-timeout-salvage 交付），无「exit_code≠0 且尾部 assistant 为 <synthetic>（CLI 断流合成占位消息）改记 failed/partial」的收尾分类，core/self_review.py 零相关改动。
  - 调查评估：核实：两告警清账字段、窗内零 429、synthetic 判别面代码三处只读回源。根因同前八窗：收尾分类以结果行存在为主判据、不交叉核验 exit_code 与尾部 synthetic 标记；自查信号按设计止于人工核对，本次人工终以清账消费。与存量关系：该修复建议在前窗自进化复核中被判「建议不合理」，框架车道不会自动承接，只能人工修码；同族第三条告警 287fbb68e971 此前已按先例清账，本窗两件清账后该族提醒面全部出清。结论：告警空转问题已由人工动作解决（三条历史条目据此判闭环），分类缺口本身仍开放——修复未落地期间每次 429 收尾期复发都会再污染成功统计且无告警兜底（清账后自查信号仍会新建，但人工核对滞后暴露面如旧）。
  - 建议：人工在收尾分类点补「exit_code 不为 0 且尾部 assistant 为 <synthetic> 时改记 failed/partial」小改，使失败统计不依赖自查信号兜底；落地前若再现 429 死亡 run，及时按先例清账新建的自查告警。

- **散件WIP链上告警清1剩2，核销联动缺口持续**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：用户已裁决主树滞留文件全量提交（11-21 提交 e62a0200a）后，散件 WIP（主树未提交改动）链上 3 条告警中 1 条已由人工清账，剩余 2 条处置链告警仍 pending 约 3 天，将继续挂超期提醒面并沿老化阶梯升级；「基线核销、链上悬置」的认领核销联动缺口原样开放。
  - 证据：告警 4cfe4cd1b14d（第 11 度人工升级告警）实测 handled=true、handled_at=2026-11-22T03:58（与幻影两条同批清账）；f65493462940 与 aa6b451d461d（第 12 度处置中标记与复发再告警，均 11-20T19:27/19:32 创建）handled=false 至窗末约 2.9 天；核销实现 core/worktree_manager/stray_wip.py 按 kind==SIGNAL 过滤候选——escalation/disposition 条目不在自动核销面（上窗已核实的代码级结论，本窗无改动）；当前主树 git status 零输出（问题本体已解，纯告警尾账）。
  - 调查评估：核实：三条告警 handled 状态与清账时刻、代码过滤面、主树净态逐一度核。根因同上窗：认领核销机制（evo-add-stray-wip-claim-reconcile 交付）的署名互斥条款刻意把人工处置轮排除在自动核销外（保守侧正确），但指纹文件集全部入库后链上条目不跟进，形成「问题已解、告警不灭」，只能靠人工逐条清账（本窗清 1 剩 2 证明人工清账节奏慢于老化节奏）。与存量关系：2026-11-22#可改进#2 的部分事实更新——3 条清 1，机制缺口未落地；与归档 spec 冻结告警条目同属「告警生命周期与终态无联动」家族但触发面不同。结论：重述（部分好转），残余 2 条，机制缺口仍开放。
  - 建议：认领核销命中时对同指纹的 escalation/disposition 链上条目做联动收口或注记（resolve_note 带覆盖提交 SHA、保留人工追认位）；短期人工把剩余 2 条按先例清账（注记指向提交 e62a0200a）。

- **纯文本轮通胀code-review两连窗触发线达成，code-fix车道首窗**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗 3 个 run 命中：夜间审查 run code-review-1795277035 事件侧聚合 3610 轮中 2102 轮纯文本（58.2%），构成 code-review 车道连续第二窗命中——按现行响应规则（同车道连续两窗命中即做模型对照与提示词收敛试验）触发条件本窗达成；另 code-fix 车道两个 run 首窗命中（56.5% 与 51.3%）。复发敞口为每窗多烧一轮演化复核注意力。
  - 证据：三 run 终态 run_metrics 逐字段核对：code-review-1795277035 turns=3610/text_turns=2102/model=glm-5.3-flash（input_tokens=450，父 run 编排层计量、轮数来自事件侧子代理聚合）；code-fix-1795322096 turns=124/text_turns=70/input_tokens=128228、code-fix-1795324297 turns=117/text_turns=60/input_tokens=122186，model 均 glm-5.3-flash；上窗命中的 impl 与 planner 车道本窗零命中；上窗发现的 run_metrics model 字段回填退化已恢复（本窗 3/3 离群 run 字段齐备，对照试验无字段障碍）。
  - 调查评估：核实：三 run 占比、轮数、model 与 input_tokens 按摘要+档案双源核对一致。与存量关系：响应机制 evo-text-turn-inflation-response 的输出纪律仅覆盖 planner-plan 车道（本窗该车道零命中，初步正面信号持续）；code-review 车道上窗（1795190463，50.5%）首窗、本窗第二窗，触发线达成；code-fix 车道记首窗留痕。根因未定（模型输出行为漂移假说，检测 spec 原文口径），本窗新旁证是命中集中在 glm-5.3-flash 而换道 deepseek 的 run 占比历来极低（11-14 窗实测 7%）。结论：触发条件已满足，响应端落地时机成熟，不再观察。
  - 建议：按现行规则执行首次收敛试验：按 run_metrics 的 model 字段出 code-review 与 code-fix 两车道对照报告，先对持续命中的夜审 run 做提示词收敛试验（如压缩逐轮叙述性输出指引、审查批次的发现去重口径），code-fix 车道留痕至第二窗命中后纳入；可与 API 停滞聚合出口同一个小 spec 承接（同数据源 run_metrics）。

## 2026-11-24

### 浪费
- **API停滞16窗持平75.8分钟，夜审车道再越线告警积压**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 4 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）4547.6 秒约 75.8 分钟纯墙钟等待，与上窗 76.8 分钟持平，为十六窗序列高位徘徊段；夜间审查单 run 停滞 51.4 分钟使 code-review 车道当日累计第二次越过 30 分钟预算线，且三条车道预算越线告警全部未清账。零失败零金额损失，损失面全在墙钟。
  - 证据：数据摘要第 6 节 4 行逐项回源 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）吻合：code-review-1795363493（本夜全仓审查 run，3.07 小时 1358 轮、成本 122.67 美元）stalls=27/total=3082.1s/max=230.8s，evo-1795372531 stalls=7/total=1024.8s/max=320.6s，evo-1795364415 与 evo-1795371027 各 2 次 219.2s/221.6s；车道预算越线告警 9c482cc956f2（车道 API 停滞日累计超阈值信号，11-22T19:10Z 落账）原文「lane=code-review 当日累计 3082s 超阈值 30 分钟」；存量同族告警 a61ce1ab10e6（11-19 code-review 越线）与 87034aec1b26（11-22 code-fix 越线）实测 handled=False 仍挂账。
  - 调查评估：在夜审与自进化复核两车道暴露。核实：4 行按聚合行口径相加得 4547.6s（终态指标行无 total 字段，与历窗同口径转引），抽夜审 run 终态行原值逐字段吻合（latency_stalls=27、latency_max=230.774、latency_stall_total_seconds=3082.062），车道级日汇总 code-review 3082.1s（超线 171%）、evolution 1465.6s（24.4 分钟未超线）与逐 run 行精确自洽。单轮超 300 秒升级线样本 1 个（evo-1795372531 max=320.6s），终态 success 被 success 豁免面（曾停滞但正常完成的 run 不升级，monitor-escalated-signal-negative-controls 修复的有意设计）放行，窗内 api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）零出现与之吻合。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 76.8 为回升第一窗、本窗 75.8 持平微降 1.0 分钟，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting 交付）持续生效且本窗第二次触发 code-review 车道，该 spec 全勾仍滞留 spec/changes/ 活跃区（活跃 spec 54 个未变）；上窗建议人工清账两条已过时 info 告警未执行，本窗又落一条，同族积压至 3 条全部 handled=False——越线窗口均已翻页，留账只添提醒噪音。结论：持平留痕零代码动作，告警积压是唯一可行动面。另核实窗末在跑的 code-review-1795449665（本地 11-24 00:01 后起跑）为正常夜审起点非滞留残留；窗内 daemon 全程稳定零停机零重启（唯一 Shutting down 行在上窗），「重启杀 run」连续第三窗未复发。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；人工批量清账三条已翻页的 info 级预算越线告警（9c482cc956f2、a61ce1ab10e6、87034aec1b26）；顺带推动 evo-add-lane-stall-daily-budget-accounting 归档收尾（已生效交付滞留活跃区又一窗）。

### 失误
- （当日无）

### 可改进
- **蒸馏欠账第7天major第7拍，接受队列涨至21条（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：两个已归档 spec 的知识蒸馏（归档件提炼知识页的车道）欠账进入第 7 天零补账，窗末第 7 拍 major（每日逐级加码的催办级别）落账；同源自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 7 天无接受批次，pending 队列从 18 条涨至 21 条、两条可闭环既有缺口的承接种子继续滞留，属持续恶化。
  - 证据：催办告警 58a816cde98d（knowledge_distill_retry_stale 蒸馏重试台账欠账催办信号第 7 拍）2026-11-23T16:01Z 落账「欠账超 24 小时未重试（1 条）：evo-impl-worktree-preservation-refs、evo-scenario-exec-tree-isolation（登记 2026-11-17）」，与前六拍全部 handled=False；重试状态文件实测 last_severity=major、last_reminded_date=2026-11-24；自进化条目台账实测 pending 21 条（上窗 18）、drafts 目录 21 个、最老 13dbc65e1557 登记 2026-11-16T16:57Z 约 7.2 天；窗内 spec/knowledge/ 零蒸馏补账提交。
  - 调查评估：核实：催办节拍（第 7 拍）、重试状态文件、pending/drafts 计数 18→21、最老条目时间戳逐一度核；新增 3 条 pending 为上窗自省 worth_spec 条目（4e6e5ed0007d 纯文本轮通胀收敛试验承接，11-22T16:49Z 登记）与两个自进化分析 run 产出（78f5fb9144cb 评审与修复链停滞、cb04536e07b3 重启后必重告），全部等人工接受。根因同前四窗：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），蒸馏欠账需人工补账或勾选台账行，自动面仅按 24 小时节拍催办并维持 major。与存量关系：6033534dfc34（蒸馏「决定不重试」行终局出口+unrecognized_model 瞬态改判）与 deb14643f2be（quality-gates 写侧校验）种子仍在队列；quality-gates 形态漂移本窗零复发但缺口未修。结论：合并重述 2026-11-21#可改进#1、2026-11-22#可改进#3、2026-11-23#可改进#1（恶化），新增事实是队列 18→21、欠账第 7 天、上窗自省承接条目本身入队滞留。
  - 建议：在 dashboard 设置页自进化页签对 21 条 pending 批量裁决（逐条同意或拒绝，优先放行 6033534dfc34 与 deb14643f2be 两条种子），或打开 self_evolution.auto_accept 根除排队；人工触发一次两 spec 蒸馏补账或勾选 todo 台账行，止住 major 告警逐日升级。

- **audit疑点积压55天第55拍落库，仲裁文件仍未创建（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）发现的 13 条待人工仲裁疑点积压至 55 天，仲裁登记文件至今不存在，每日一拍聚合提醒窗末落库第 55 拍，知识矛盾悬置与每日提交噪音双重成本继续累积，属持续恶化的人工闭环欠账。
  - 证据：成对提交 188d63df6（todo 聚合提醒「13 条待人工仲裁（最长龄期 55 天）」）与 69e18f90f（体检留痕）于本地 11-24 00:01 落库（恰在窗界，体检完成日志 2026-11-23T16:01:44Z 同秒，本回顾取数后核得）；上一拍 3e3731fd3 为 54 天版，逐日加一的提醒序列完整；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费的文件）实测不存在；findings 台账实测 status=escalated 恰 13 条（suspected 5、exempt 24）与提醒文案吻合。
  - 调查评估：核实：提醒提交序列、仲裁文件存在性、findings 计数三处只读回源，积压持续、登记通道零进展。根因同前：仲裁动作只能由人工按指纹逐条登记（框架仅负责每日聚合提醒与龄期计数），用户侧长期未执行，属人工闭环缺失非框架缺陷。与存量关系：体检与聚合提醒机制本身工作正常（本窗体检照常完成、龄期计数准确）；「同指纹超 7 天未消费降频为每周一拍」的提醒面改造建议连续六窗未承接。结论：合并重述 2026-11-21#可改进#2、2026-11-22#可改进#4、2026-11-23#可改进#2（恶化），55 天欠账继续挂账，第 56 拍已在途。
  - 建议：用户一次性按 findings 台账 13 条 escalated 指纹在仲裁文件登记决定，框架自动消费后提醒即停；或采纳降频改造建议（同指纹超 7 天未消费降为每周一拍）消除每日提交噪音。

- **归档spec冻结告警滞留约7天critical无清账（恶化）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：两条已归档 spec 的冻结类告警（spec 归档后其关联告警未联动闭合而滞留老化面）已满约 7 天无人清账，其中一条已升级 critical，人工面持续挂无效待办；归档与撤销终态的告警联动闭合缺口连续第六窗无承接。
  - 证据：告警 60b032af99b0（处置告警老化升级 warning，pending 超 120 分钟未人工处置时落账，2026-11-16T16:43Z）与 b1b142eb677a（同族 aging critical，11-16T20:43Z）实测 handled=False 至窗末约 7.2 天；对象均为已归档重复立项 spec evo-fix-self-review-window-gap；admin-ops 域「SPEC 软删除联动关闭关联告警」能力（add-spec-softdelete-alert-linkage 交付）只覆盖软删除终态，归档与撤销不在覆盖列；窗内零联动面代码改动。
  - 调查评估：核实：两告警 handled=False 与龄期、联动面覆盖范围只读回源，滞留持续、缺口未修。根因不变：告警生命周期联动只覆盖软删除终态，归档与撤销终态迁移不触发关联告警闭合，aging 升级器（pending 超时逐级加码的升级器）只看 pending 时长、不核验关联 spec 是否已终态。与存量关系：软删除联动为既有能力模式，扩展到归档与撤销属边界补全非新能力；前五窗已登记、本窗零进展。结论：合并重述 2026-11-21#可改进#3、2026-11-22#可改进#5、2026-11-23#可改进#3（恶化），龄期约 6 天到约 7 天，critical 空挂时长继续累积。
  - 建议：把软删除联动模式扩展到归档与撤销终态（spec 终态迁移时联动关闭关联 pending 与 aging 告警），或 aging 升级前核验关联 spec 已终态即静默闭合留痕；两条存量告警人工清账。

- **散件WIP链上告警两条滞留约4天（持续）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：用户已裁决主树滞留文件全量提交（11-21 提交 e62a0200a）后，散件 WIP（主树未提交改动）链上剩余 2 条处置告警仍 pending 约 3.9 天，将继续挂超期提醒面并沿老化阶梯升级；「基线核销、链上悬置」的认领核销联动缺口原样开放。
  - 证据：告警 f65493462940（第 12 度处置中标记，2026-11-20T19:27Z）与 aa6b451d461d（第 12 度复发再告警，19:32Z）实测 handled=False 至窗末约 3.9 天；当前主树 git status 零输出（问题本体已解，纯告警尾账）；核销实现 core/worktree_manager/stray_wip.py 按 kind==SIGNAL 过滤候选——escalation/disposition 条目不在自动核销面，窗内无改动。
  - 调查评估：核实：两告警 handled 状态、龄期、主树净态逐一度核，本窗零进展（2 条纹丝未动）。根因同前两窗：认领核销机制（evo-add-stray-wip-claim-reconcile 交付）的署名互斥条款刻意把人工处置轮排除在自动核销外（保守侧正确），但指纹文件集全部入库后链上条目不跟进，形成「问题已解、告警不灭」，只能靠人工逐条清账（人工清账节奏持续慢于老化节奏）。与存量关系：2026-11-22#可改进#2、2026-11-23#可改进#5 的持续重述。结论：重述（持续），联动缺口仍开放。
  - 建议：认领核销命中时对同指纹的 escalation/disposition 链上条目做联动收口或注记（resolve_note 带覆盖提交 SHA、保留人工追认位）；短期人工把 2 条按先例清账（注记指向提交 e62a0200a）。

- **纯文本轮通胀触发线达成满两窗，收敛试验仍未启动（持续）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗零命中：摘要初筛离群零行，窗内 4 个 run 终态行纯文本占比最高 46.2% 未过线；但上窗已达成的 code-review 车道两连窗触发线对应的首次收敛试验（按 model 字段出对照报告+提示词收敛）连续第二窗未启动，响应端缺口持续。
  - 证据：数据摘要第 6 节本窗仅 api-stall 4 行、初筛离群零行；回源 4 run 终态 run_metrics：code-review-1795363493 text_turns=58/1358（4.3%）、evo-1795364415 89/507（17.6%）、evo-1795371027 228/493（46.2%）、evo-1795372531 34/255（13.3%），无 run 过线；承接条目 4e6e5ed0007d（纯文本轮通胀收敛试验，上窗自省产出自动登记 worth_spec）实测 pending 约 7 天等人工接受。
  - 调查评估：核实：4 run 终态行占比逐一度核（口径注记：上窗 code-review 命中为事件侧子代理聚合口径 3610 轮含 43 批次，本窗夜审初筛零命中即事件侧聚合未过初筛线，父 run 终态行 4.3% 作旁证）。与存量关系：响应机制 evo-text-turn-inflation-response 的输出纪律仅覆盖 planner-plan 车道（连续第二窗零命中，正面信号持续）；code-review 两连窗触发线已于上窗达成，承接路径唯一在人工接受批次（4e6e5ed0007d 滞留 pending），自动面无通道。根因未定（模型输出行为漂移假说，检测 spec 原文口径），本窗命中静默与承接条目滞留并存。结论：触发线达成后响应端连续两窗未动，本窗如实记录，待接受批次消费后自然闭环；本窗命中静默使同车道连窗计数归零，不构成恶化。
  - 建议：随 pending 批量裁决放行 4e6e5ed0007d，执行首次收敛试验（code-review 车道按 model 字段对照+提示词收敛试验）；若下窗夜审再现命中而条目仍 pending，随蒸馏欠账条目一并升级提醒。

## 2026-11-25

### 知识真相源
- audit 语义项转写失败：contradiction（spec/knowledge/domains/code-fix-lane/code-fix-config.md × spec/knowledge/domains/code-fix-lane/code-fix-safe-stop.md），请人工核查

## 2026-11-26

### 知识真相源
- audit 语义项转写失败：contradiction（spec/knowledge/domains/daemon-runtime/auto-update.md × spec/knowledge/domains/harness-integration/dsh-session-hygiene.md），请人工核查

## 2026-11-27

### 失误
- （当日无）

### 可改进
- **蒸馏欠账第10天两拍major落账，归档spec知识页缺位**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：两个已归档 spec（evo-impl-worktree-preservation-refs、evo-scenario-exec-tree-isolation）的知识蒸馏（归档件提炼知识页的车道）欠账进入第 10 天零补账，窗内第 9、10 两拍 major 级催办告警落账均无人处置，归档件知识页持续缺位，比上窗登记时的第 7 天再恶化 3 天。
  - 证据：告警 0c47a4315a6f 与 88a00920ae66（knowledge_distill_retry_stale 蒸馏重试台账欠账催办信号，分别 11-25T16:03Z 与 11-26T16:00Z 落账）handled=false，后者原文「欠账 10 天」；.fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-11-27；git log 窗内两 spec 零补账提交；催办建议文案已细化为「重发蒸馏时约束知识页链接范围（链接越出知识真相源目录即违规），或人工整理归档知识页后勾销」。
  - 调查评估：核实：两拍告警、状态文件、零补账提交逐一度核，欠账天数（登记 2026-11-17）与提醒序列连续。根因同前窗口径：被判「不重试」的台账行无终局出口（evo-fix-distill-retry-ledger-auto-close 已合入件范围外明文「不自动重试蒸馏」），欠账行每 24 小时催办空转。与存量关系：唯一承接种子 6033534dfc34 已被保留清理删除（见本窗保留清理条目），缺口回到无承接状态。结论：重述 2026-11-24#可改进#1 的蒸馏半边（恶化：第 7 天→第 10 天），欠账本体与承接被删两线都需人工动作。
  - 建议：人工触发一次两 spec 蒸馏补账（重发时约束知识页链接范围）或勾销 .fenix/todo.md 蒸馏重试行止住催办空转；顺带在保留清理状态门落地前重新登记终局出口种子。

- **audit疑点积压至58天且增至17条，仲裁文件仍未创建**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）的待人工仲裁疑点积压至最长龄期 58 天且条目从 13 条增至 17 条（两天净增 4 条，含知识页互相矛盾的 contradiction 语义项转写失败新例），仲裁登记文件至今不存在，每日一拍聚合提醒继续空转，知识矛盾悬置与每日提交噪音双重成本继续累积。
  - 证据：窗末成对提交 0a59749b2（todo 聚合提醒「17 条待人工仲裁（最长龄期 58 天）」）与 ce795e254（体检留痕）于本地 11-27 00:00 落库；相邻前一拍 b5e062d17（11-26 00:03）为 16 条 57 天版，逐日递增序列完整；.fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费的仲裁文件）实测不存在；新增例即 todo 2026-11-25/11-26 知识真相源两节的 contradiction（code-fix-lane 域两页互斥、daemon-runtime 与 harness-integration 两页互斥）。
  - 调查评估：核实：提醒提交序列、仲裁文件存在性、新增 contradiction 与 todo 节对应关系逐一度核（11-24 窗 13 条 55 天→本窗两拍 16/17 条 57/58 天，净增 4 条）。根因同前：仲裁只能由人工按指纹登记（框架负责聚合提醒与龄期计数），用户侧长期未执行，属人工闭环缺失非框架缺陷。与存量关系：体检与提醒机制按设计工作；「同指纹超 7 天未消费降频每周一拍」的提醒面改造建议连续八窗未承接；本窗新增信息是疑点面仍在扩大——知识页随 i18n 与勘误交付增长，新矛盾持续产生而唯一出口是 58 天未用的人工登记文件。结论：重述 2026-11-24#可改进#2（恶化：55 天 13 条→58 天 17 条），第 59 拍已在途。
  - 建议：用户一次性按 .fenix/knowledge_audit_findings.json 的 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架自动消费后提醒即停；或采纳降频改造（同指纹超 7 天未消费降为每周一拍）消除每日提交噪音。

- **归档spec冻结告警滞留约10天，critical无清账**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：两条已归档 spec 的冻结类告警（spec 归档后其关联告警未联动闭合而滞留老化面）已满约 10 天无人清账，其中一条 critical，人工面持续挂无效待办；归档与撤销终态的告警联动闭合缺口连续第七窗无承接。
  - 证据：告警 60b032af99b0（处置告警老化升级 warning，pending 超 120 分钟未人工处置时落账，2026-11-16T16:43Z）与 b1b142eb677a（同族 aging critical，11-16T20:43Z），对象均为已归档重复立项 spec evo-fix-self-review-window-gap，实测 handled=false 至窗末约 10.2/9.9 天；admin-ops 域「SPEC 软删除联动关闭关联告警」能力只覆盖软删除终态，归档与撤销不在覆盖列；窗内零联动面代码改动（窗内 core 提交为 code-fix 台账修复与文档/CI 件）。
  - 调查评估：核实：两告警 handled=false 与龄期、联动覆盖范围只读回源，滞留持续、缺口未修。根因不变：告警生命周期联动只覆盖软删除终态，归档与撤销终态迁移不触发关联告警闭合，aging 升级器（pending 超时逐级加码的升级器）只看 pending 时长不核验关联 spec 是否已终态。与存量关系：软删除联动（add-spec-softdelete-alert-linkage 交付）为既有模式，扩展到归档与撤销属边界补全非新能力；前六窗已登记、本窗零进展。结论：重述 2026-11-24#可改进#3（恶化：约 7 天→约 10 天），critical 空挂时长继续累积。
  - 建议：把软删除联动模式扩展到归档与撤销终态（spec 终态迁移时联动关闭关联 pending 与 aging 告警），或 aging 升级前核验关联 spec 已终态即静默闭合留痕；两条存量告警人工清账。

- **散件WIP链上告警两条滞留约7天，核销联动缺口持续**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：用户已裁决主树滞留文件全量提交（11-21 提交 e62a0200a）后，散件 WIP（主树未提交改动）链上剩余 2 条处置告警仍 pending 约 7 天，将继续挂超期提醒面并沿老化阶梯升级；「基线核销、链上悬置」的认领核销联动缺口原样开放。
  - 证据：告警 f65493462940（第 12 度处置中标记，2026-11-20T19:27Z）与 aa6b451d461d（第 12 度复发再告警，19:32Z）实测 handled=false 至窗末约 7.2 天；当前主树 git status 零输出（问题本体已解，纯告警尾账）；核销实现 core/worktree_manager/stray_wip.py 按 kind==SIGNAL 过滤候选，escalation/disposition 条目不在自动核销面（既有代码级结论，窗内无改动）。
  - 调查评估：核实：两告警 handled 状态、龄期、主树净态逐一度核，本窗零进展（两条纹丝未动）。根因同前三窗：认领核销机制（evo-add-stray-wip-claim-reconcile 交付）的署名互斥条款刻意把人工处置轮排除在自动核销外（保守侧正确），但指纹文件集全部入库后链上条目不跟进，形成「问题已解、告警不灭」，只能靠人工逐条清账。与存量关系：与归档 spec 冻结告警条目同属「告警生命周期与终态无联动」家族但触发面不同；前窗已登记、本窗零进展，人工清账节奏持续慢于老化节奏。结论：重述 2026-11-24#可改进#4（恶化：约 4 天→约 7 天）。
  - 建议：认领核销命中时对同指纹 escalation/disposition 链上条目做联动收口或注记（resolve_note 带覆盖提交 SHA、保留人工追认位）；短期人工把 2 条按先例清账（注记指向提交 e62a0200a）。

### 输出纪律观察
- **审查车道输出纪律观察窗（evo-add-review-lane-text-turn-convergence）**
  - 自进化：观察条目 / 处理：自省车道跟进
  - 观察对象：code-review 与 code-fix 两车道的纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）；响应手段为两模板新增/升级的「输出纪律（逐轮叙述性输出约束）」节（agents/code-review.md、agents/code-fix.md）。
  - 对照基线（2026-11-27 实测，.fenix/runs/archive/*.jsonl 的 run_metrics 事件行）：code-review 命中 3 个（1795190463 50.47%、1795277035 58.23%、1795709077 50.48%）；code-fix 命中 4 个（1794656523 60.16%、1795322096 56.45%、1795324297 51.28%、1795638245 57.55%）；详表见 spec/changes/evo-add-review-lane-text-turn-convergence/baseline.md。
  - 止损判据：按 spec/knowledge/domains/agent-runtime/planner-plan-output-discipline.md 止损规则——后续观察窗由自省车道按 midflight-outlier-screening 既有检测复看，连续 3 轮迭代（观察窗）占比无压降，转模型版本对照处置，不在提示词层继续迭代。

## 2026-11-28

### 知识真相源
- audit 待人工发现：spec/knowledge/domains/worktree-vc/push-git-env-precheck.md：锚点悬空: N/A
- audit 待人工发现：spec/knowledge/domains/verify-pipeline/scenario-timeout-unit-contract.md：锚点悬空: timeout/duration
- audit 待人工发现：spec/knowledge/domains/verify-pipeline/scenario-env-coupling.md：锚点悬空: exact/contains/regex
- audit 待人工发现：spec/knowledge/domains/test-engineering/assembly-gap-real-factory.md：锚点悬空: fenix-dsh-dashboard-bridge/src/client/projectSync.ts；锚点悬空: fenix-dsh-dashboard-bridge/src/client/index.ts；锚点悬空: fenix-dsh-dashboard-bridge/tests/projectSync.test.ts
- audit 待人工发现：spec/knowledge/domains/harness-integration/dsh-session-hygiene.md：锚点悬空: admin/arbiter
- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/project-home-tab.md：锚点悬空: tab/path
- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/fenix-dash-bridge-workspace-nav.md：锚点悬空: fenix-dsh-dashboard-bridge/src/client/index.ts；锚点悬空: fenix-dsh-dashboard-bridge/src/client/panels.tsx；锚点悬空: fenix-dsh-dashboard-bridge/src/client/locate.ts；锚点悬空: fenix-dsh-dashboard-bridge/src/client/projectSync.ts；锚点悬空: fenix-dsh-dashboard-bridge/src/client/wsTooltip.ts；锚点悬空: fenix-dsh-dashboard-bridge/tests/srcContract.test.ts；锚点悬空: fenix-dsh-dashboard-bridge/tests/projectSync.test.ts；锚点悬空: fenix-dsh-dashboard-bridge/tests/wsTooltip.test.ts
- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/dsh-web-password-login.md：锚点悬空: fenix-dsh-auth/index.js；锚点悬空: fenix-dsh-auth/client.js；锚点悬空: fenix-dsh-auth/tests/host.test.mjs
- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/dsh-web-clipboard-fallback.md：锚点悬空: fenix-dsh-clipboard-fallback/client.js；锚点悬空: fenix-dsh-clipboard-fallback/index.js；锚点悬空: fenix-dsh-clipboard-fallback/package.json；锚点悬空: fenix-dsh-clipboard-fallback/cordis.patch.yml；锚点悬空: deepseek-ai/dsh-client-ui-primitives
- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/dsh-sidebar-right-tab-contract.md：锚点悬空: fenix-dsh-dashboard-bridge/src/client/rightTab.tsx；锚点悬空: fenix-dsh-dashboard-bridge/src/client/locate.ts；锚点悬空: fenix-dsh-dashboard-bridge/src/client/index.ts；锚点悬空: fenix-dsh-dashboard-bridge/tests/rightTab.test.ts；锚点悬空: fenix-dsh-dashboard-bridge/tests/locate.test.ts
- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/dsh-plugin-host-follow.md：锚点悬空: source/origin/kind/；锚点悬空: locale/theme；锚点悬空: fenix-dsh-session-advanced-search/src/client/hostFollow.ts；锚点悬空: fenix-dsh-dashboard-bridge/src/client/index.ts；锚点悬空: fenix-dsh-dashboard-bridge/src/client/localeFollow.ts；锚点悬空: fenix-dsh-dashboard-bridge/src/client/themeFollow.ts；锚点悬空: fenix-dsh-dashboard-bridge/src/client/pluginLocale.ts；锚点悬空: fenix-dsh-dashboard-bridge/tests/localeFollow.test.ts；锚点悬空: fenix-dsh-session-advanced-search/tests/hostFollow.test.ts
- audit 待人工发现：spec/knowledge/domains/daemon-runtime/auto-update.md：锚点悬空: status/audits/lock；锚点悬空: UpdateConfig/load_update_config；锚点悬空: _plugins_in_root/_profile_missing_new_plugins；锚点悬空: windows_service_installed/active/wait_stopped/list_services；锚点悬空: check/apply/status；锚点悬空: 0/1/2
- audit 待人工发现：spec/knowledge/domains/admin-ops/adjudication-auto-exec.md：锚点悬空: cap/grace/aging

## 2026-11-29

### 浪费
- **API停滞十七窗回落至63.8分钟，夜审车道逼近预算线、三条过时告警仍挂账**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：窗口内 6 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）3829.4 秒约 63.8 分钟纯墙钟等待，为十七窗序列（92→370→175.5→210.1→174.0→51.1→78.8→31.7→416.6→68.2→50.7→18.6→63.2→38.3→76.8→75.8→63.8）的回落窗；夜审单 run 停滞 27.9 分钟逼近 30 分钟车道预算线未破；零失败零金额损失，损失面全在墙钟；三条已翻页的车道预算越线 info 告警连续第五窗挂账。
  - 证据：车道级日汇总三行相加：code-fix 1569.5s/4run、code-review 1671.7s/1run、evolution 588.2s/1run=3829.4s；抽 3 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）核对吻合：code-fix-1795804457 stalls=7/max=178.9s、code-fix-1795807313 stalls=1/max=121.3s、code-fix-1795811810 stalls=9/max=83.9s；夜审 code-review-1795795333（夜间全仓审查 run）stalls=19/合计 1671.7s；单轮超 300 秒升级线样本为零（全窗最长 178.9s），api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）零出现与之吻合；挂账告警 a61ce1ab10e6（code-review 车道 11-19 预算越线 info）、87034aec1b26（code-fix 车道 11-22 越线）、9c482cc956f2（code-review 车道 11-22 越线）实测 handled=False。
  - 调查评估：在 code-fix 台账修复密集批与夜审车道暴露。已核实事实：合计按车道日汇总相加重算、抽样与档案终态行逐项吻合；本窗车道预算告警零新增（code-review 1671.7s=27.9 分钟未破 30 分钟线，与摘要口径一致）。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，既有留痕），不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 75.8、本窗 63.8 回落，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting 交付，本窗已归档入库 e6a788918）按设计工作；上窗建议人工清账三条已翻页 info 告警连续第五窗未执行，本窗零新增但存量积压原样。结论：回落留痕，零代码动作；唯一可行动面是告警清账。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径；人工批量清账三条已翻页 info 级预算告警（a61ce1ab10e6、87034aec1b26、9c482cc956f2）。

### 失误
- （当日无）

### 可改进
- **幻影成功分类缺口未修，本窗新添2例fast-track秒挂且告警超24小时无人消费**
  - 自进化：问题不成立 / 建议不合理 / — 不需要
  - 影响：死于 429 限流（上游请求过量拒绝）的 run 被收尾链按结果行存在记成 success 的分类缺口（幻影成功）本窗新增 2 例——两个 fast-track 实现 run 429 秒挂仅 4 秒即死、零成本零轮次，仍被记 success；自省信号面捕获后两条升级告警已超 24 小时无人消费（数据摘要超期提醒 2 条即此）。缺口持续未修，每次 429 收尾期复发都会污染成功统计并新增老化告警。
  - 证据：告警 ed8a896db812 与 f5f1e198e70e（self_review_phantom_failure，自省分类疑幻影失败信号）分别指向 impl-evo-repair-lane-credential-probe-fix-1795770032-a1 与 impl-evo-add-review-lane-text-turn-convergence-1795771053-a1；两档案尾部形态一致：api_retry error_status=429 两次耗尽 → model=「<synthetic>」（CLI 断流合成占位消息）→ run_metrics（duration 4.05/4.26 秒、turns=1、成本 0）→ error「Exit code: 1」，daemon 侧终态记 success；另三个台账修复大批 run 收尾自述「429 死亡子代理按降档纪律串行重做补齐」（code-fix-1795804457 首波 3 组、1795807313 两例），降档救回面按设计工作。
  - 调查评估：在自进化两 spec 的 fast-track 实现与 code-review-fix 台账修复批暴露，重述 2026-11-14#可改进#1（新增 2 例，恶化）。已核实事实：两 run 档案尾部五要素逐一度核；4 秒秒挂为该家族新亚型（既往为长跑死亡）。根因同既往结论：收尾分类以结果行存在为主判据、不交叉核验 exit_code 与尾部 synthetic 标记，产物侧失败被记账面吞掉；自查信号按设计止于人工核对（负控面正常），无人值守夜间人工核对滞后即老化。与存量关系：core/agent_runner/runner.py 的 synthetic 判别仅覆盖「Request timed out」单轮超时通道（evo-code-fix-api-timeout-salvage 交付），无「exit_code≠0 且尾部 synthetic 改记 failed」的收尾分类（11-23 窗代码级结论，本窗未见反证）；该修复在前窗自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码。结论：确定性可修、持续开放；本窗除 2 例秒挂外另有 5 组子代理 429 死亡靠降档纪律救回（非浪费），收尾密集期 429 复发概率仍高。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed 或 partial」小改，使失败统计不依赖自查信号兜底；两条存量告警比照先例清账（本窗两例 429 秒挂零成本零轮次、产物无损失，核对后即可销账）。

- **code-fix全批证伪收尾遭拒合回弃件，ignored标记条目进批派发且告警文案误导**
  - 自进化：问题部分成立 / 建议不合理 / — 不需要
  - 影响：code-review 台账修复批（spec=code-review-fix 第 1 批）7 个条目全部在批内取证证伪为竞态假失败、零修复收尾，合并门按「全批 ignored 收尾分支」拒合回并弃置分支上 3 个提交（留 SHA 可捞回）；实损小（run 仅 2 轮取证），但暴露两个缺口：组 3 三条批前已带 fenix-ignore 标记的条目仍被选进批派发，弃件告警文案暗示有修复成果丢失徒增人工核对负担。
  - 证据：告警 a6ee9f649d8b（code_fix_batch_discarded，code-fix 弃件留证信号）evidence：branch=fenix/code-review-fix-1795794141、commits=f2d9d3ae4c9/1f9ff58873ad/687184931389 共 3 个、item_ids 7 个、拒合回原因 no_effective_fix（全批 ignored 完成收尾分支，混合批残余产物不合回）；run code-fix-1795794149（2026-11-27T15:42-15:45Z）收尾自述「7 条全部证伪为竞态假失败——组 3 三条已有 fenix-ignore 标记且理由仍适用（复测确认零改动），组 1/2 四条已补加标记并随 commit f2d9d3ae4 落盘，全批取证证伪零修复工作量（2 轮取证）」。
  - 调查评估：在 code-review-fix 台账第 1 批修复派发时暴露。已核实事实：分支与 3 提交在档（git log）、run 档案收尾自述原文、告警 evidence 逐一度核。根因分层：拒合回与弃件留证是 code-fix-merge-gate 能力页（2026-11-16 入库）的设计内行为（全批 ignored 收尾分支同治、弃件强制留证完整 SHA），按设计工作；缺口一在选批面——组 3 三条批前已带 fenix-ignore 标记仍进批（run 自述原文），分片产物行的 fenix-ignore 标记与台账聚合层 status 的同步或选批过滤存在缺口，具体哪一层未核实（两假说并存，不预设）；缺口二在告警文案——「修复提交被弃置（附完整 SHA，可人工捞回）」对全批证伪零修复形态有误导（弃的是标记落盘件非修复成果，无需捞回）。与存量关系：code-review-fix-pacing 能力页明文选批窗口判定仅在 open 池进行、resolved/ignored 残留锚不参与——本例说明该排除未覆盖「分片行带 fenix-ignore 标记但台账 status 未终态」的形态。结论：一次性小量级噪音 + 选批面标记识别缺口，可随 code-fix 车道下次交付顺带落地。
  - 建议：选批面把「分片产物行带 fenix-ignore 标记且理由未撤销」的条目视同 ignored 排除出批；code_fix_batch_discarded 告警对「全批证伪零修复」形态改写文案（弃件为标记落盘件、无需捞回）；本条告警 a6ee9f649d8b 人工核对后清账。

- **蒸馏欠账进入第12天催办继续落账，人工面本窗大量介入但补账仍未发生**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：两个已归档 spec（evo-impl-worktree-preservation-refs、evo-scenario-exec-tree-isolation）的知识蒸馏（归档件提炼知识页的车道）欠账进入第 12 天（登记 2026-11-17）零补账，窗内催办告警继续落账无人处置，归档件知识页持续缺位；本窗人工面大量动作（自进化队列消费、滞留 spec 归档、散件 WIP 收编）但蒸馏补账不在其中。
  - 证据：告警 04b824acb6f1 与 eae941df33c4（knowledge_distill_retry_stale，蒸馏重试台账欠账催办信号）窗内落账均 handled=False；重试状态文件 .fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-11-29；git log 窗内两 spec 零补账提交；对照本窗人工动作实锤：自进化 pending 队列从 21 条降至 6 条、两个滞留 spec 归档入库（提交 e6a788918、7867579ab）。
  - 调查评估：在蒸馏车道消费两个归档件时持续暴露，重述 2026-11-27#可改进#1（持续：第 10 天→第 12 天）。已核实事实：催办告警、状态文件、零补账提交、人工动作清单逐一度核。根因同前：被判「不重试」的台账行无终局出口（evo-fix-distill-retry-ledger-auto-close 已归档件范围外明文「不自动重试蒸馏」），欠账行每 24 小时催办空转，唯一出口是人工补账或勾销；原承接种子 6033534dfc34 已被保留清理删除（11-27 窗结论），缺口回到无承接状态。与存量关系：催办与 major 升级机制按设计工作；本窗人工面活跃证明人工通道畅通，蒸馏补账属遗漏而非阻塞。结论：欠账本体持续，人工一次动作即可止住。
  - 建议：人工触发一次两 spec 蒸馏补账（重发时约束知识页链接范围不越出知识真相源目录）或勾销 todo 台账蒸馏重试行；如认可该缺口，在保留清理状态门落地前重新登记终局出口种子。

- **audit疑点17条escalated零消费仲裁文件未建，11-28再落13条锚点悬空待人工发现**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）的待人工仲裁疑点 17 条 escalated 零消费（与上窗持平未再增长但零进展），仲裁登记文件至今不存在；11-28 体检又新落 13 条「锚点悬空」待人工发现（知识页代码锚点指向的路径不存在），知识矛盾悬置与逐页核查欠账双线累积。
  - 证据：体检台账 .fenix/knowledge_audit_findings.json 实测 46 条：escalated 17、suspected 5、exempt 24；其中 11-26 命中的 contradiction（spec/knowledge/domains/daemon-runtime/auto-update.md × spec/knowledge/domains/harness-integration/dsh-session-hygiene.md 两知识页互相矛盾）仍 escalated 在档；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）实测不存在；11-28 的 13 条锚点悬空待人工发现载于 todo.md（dashboard-frontend 域 8 页、daemon-runtime/auto-update.md 等，多为 dsh 插件仓路径）。
  - 调查评估：在知识体检的人工消费面暴露，重述 2026-11-27#可改进#2（持续：最长龄期 58 天、17 条零消费）并覆盖 11-28 新落 13 条待人工发现。已核实事实：findings 计数、矛盾条在档状态、仲裁文件不存在逐一度核；本窗 todo 聚合提醒未再逐日落库（窗内 git log 无 audit 聚合提醒提交），提醒噪音暂歇但欠账本体未动。根因同前：仲裁与锚点核查只能由人工执行（框架仅负责聚合提醒与龄期计数），属人工闭环缺失非框架缺陷。与存量关系：体检与提醒机制按设计工作；「同指纹超 7 天未消费降频每周一拍」的提醒面改造建议持续未承接。结论：矛盾悬置与锚点欠账双线零进展；锚点悬空 13 条多为跨仓路径（fenix-dsh-dashboard-bridge 等插件仓），核查成本低于矛盾仲裁，可先行消化。
  - 建议：人工一次性按 findings 台账 17 条 escalated 指纹在仲裁文件登记决定（框架自动消费后提醒即停）；锚点悬空 13 条按 knowledge-atlas 域锚点目录级放行规则逐页核查（跨仓路径按登记豁免或修正锚点）。

- **归档spec冻结告警两条滞留约12天critical无清账**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：两条已归档 spec 的冻结类告警（spec 归档后其关联告警未联动闭合而滞留老化面）已满约 12 天无人清账，其中一条 critical，人工面持续挂无效待办；归档与撤销终态的告警联动闭合缺口持续无承接。
  - 证据：告警 60b032af99b0（处置告警老化升级 warning，pending 超 120 分钟未人工处置时落账，2026-11-16T16:43Z）与 b1b142eb677a（同族 aging critical，11-16T20:43Z）实测 handled=False 至窗末约 12.0/11.8 天；对象均为已归档的重复立项 spec evo-fix-self-review-window-gap；admin-ops 域「SPEC 软删除联动关闭关联告警」（add-spec-softdelete-alert-linkage 交付）只覆盖软删除终态，归档与撤销不在覆盖列；窗内零联动面代码改动。
  - 调查评估：重述 2026-11-27#可改进#3（恶化：约 10 天→约 12 天）。已核实事实：两告警 handled=False 与龄期逐一度核。根因不变：告警生命周期联动只覆盖软删除终态，归档与撤销终态迁移不触发关联告警闭合，aging 升级器（pending 超时逐级加码的升级器）只看 pending 时长不核验关联 spec 是否已终态。与存量关系：软删除联动为既有模式，扩展到归档与撤销属边界补全非新能力；前七窗已登记、本窗零进展。结论：重述（恶化），critical 空挂时长继续累积。
  - 建议：把软删除联动模式扩展到归档与撤销终态（spec 终态迁移时联动关闭关联 pending 与 aging 告警），或 aging 升级前核验关联 spec 已终态即静默闭合留痕；两条存量告警人工清账。

- **散件WIP链上告警两条滞留约9天，本窗新处置闭环又添一条未清尾账**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：用户已裁决主树滞留文件全量提交（11-21 提交 e62a0200a）后，散件 WIP（主树未提交改动）链上剩余 2 条处置告警仍 pending 约 9 天；本窗同族新事件（用户会话退场遗留的 docs/help 文档批次滞留）已被 admin 处置闭环收编入库，但新处置又留一条 handled=False 尾账——「问题已解、告警不灭」的模式在持续复制。
  - 证据：告警 f65493462940（第 12 度处置中标记，2026-11-20T19:27Z）与 aa6b451d461d（第 12 度复发再告警，19:32Z）实测 handled=False 至窗末约 8.9 天；本窗新事件链：告警 147a0eaa0ae4（maintree_stray_wip_stale，主树散件 WIP 滞留宽限耗尽信号，指纹 3e69e4d7a9d8cfdf）→ 处置 run admin-fenix-harness-1795858623 终态 resolved「退场遗留的文档批次已整批入库（bc4952da8），主树干净」+ admin 收编提交 4817b1c0d，但 147a0eaa0ae4 与处置中标记 9b42a5bacd66 均 handled=False；当前主树 git status 干净。
  - 调查评估：重述 2026-11-27#可改进#4（恶化：约 7 天→约 9 天）并登记本窗新尾账一例。已核实事实：存量两条龄期、新事件处置链（告警→run resolved→提交 4817b1c0d/bc4952da8）、主树净态逐一度核。根因同前：认领核销机制（evo-add-stray-wip-claim-reconcile 交付）按 kind==SIGNAL 过滤候选，escalation/disposition 条目不在自动核销面（保守侧正确）；本窗新例进一步显示处置闭环与处置告警清账亦无联动，同族缺口不限于核销触发面。与存量关系：admin 处置按 maintree 散件 WIP 处置配方正确收编（知识纪律调取在提交自述中留痕），处置面零缺陷；缺口纯在告警生命周期联动。结论：重述（恶化）+新增同族实例，联动缺口证据面更厚。
  - 建议：认领核销与处置闭环两触发面对同指纹 escalation/disposition 告警做联动收口或注记（resolve_note 带覆盖提交 SHA、保留人工追认位）；短期人工把存量 2 条与新尾账按先例清账（注记指向提交 e62a0200a 与 4817b1c0d）。

## 2026-11-30

### 浪费
- **deepseek余额402级联三杀：夜审86分钟与千万token报废、两个自进化分析run连败**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：拒绝 · 删除：是
  - 影响：候选链第二档 provider deepseek-flash（备用模型通道）账户余额耗尽（HTTP 402 Insufficient Balance，欠费拒绝）在 11-28T17:29-18:28Z 一小时内连杀 3 个 run：夜间全仓代码审查 code-review-1795881796（16:03Z 起跑约 86 分钟、1678 轮、累计 input 约 1000 万 token）在 glm 段 429 限流换道 deepseek 后死于 402 本轮审查报废；自进化分析（蒸馏条目复核车道）run evo-1795889399（15.5 分钟 glm 段工作报废）与重派 evo-1795890520（起跑 2 秒即死于同一 402）同灭。夜审由续跑救回（45/45 文件覆盖全绿）、复核由 evo-1795890821 救回（8/8 条目复核完成），交付零损失；实损为 3 个报废 attempt 的墙钟与 token、加 3 条未处理告警噪音。
  - 证据：三个 run 档案尾部形态一致「result: API Error: 402 Insufficient Balance（带 request_id）→ error: Exit code: 1」；evo-1795889399 span 18:09:59→18:25:26Z（glm 429 于 18:25:24，provider switched 换道日志 18:25:25，2 秒后 402）；evo-1795890520 档案仅 10 行、18:28:40 起跑与 402 同秒级（重派直选 deepseek 秒死，实证 402 下重派无效）；升级告警 9fa0cdd34d5e 与 609c08b04391（自进化 run 失败，文案只说「产物文件未写出」不露 402 死因）；续跑 code-review-1795887232 的 manifest 字段 redispatch_of（续审挂接，指向被取代 run）=code-review-1795881796，聚合自检 45/45 全绿。
  - 调查评估：在夜间审查与自进化复核两车道暴露。已核实事实：三档案终态链、402 文本与 request_id、两次换道时刻、续跑 redispatch 挂接与 45/45 聚合自检、复核救回 run 终态逐一度核。根因分层：402 是账户欠费（确定性失败、不自愈），deepseek 欠费后仍留在候选链参与换道与重派——每个换道 run 白挨一枪、重派必再死（evo-1795890520 实证），402 无候选摘除/冷却面；且升级告警文案「产物文件未写出（CLI 退出异常）」掩盖真实死因，误导 triage（并诱发下条 daemon_errors 误报）。与存量关系：provider-models 域候选链 failover、瞬断治理与熔断、限流配额重置感知均已入库，402 余额不足形态未见摘除语义；11-14 窗 429 条目「首命中即换道评估」的方向同理适用于 402 且更强（直接摘除）。结论：运营面（充值/摘除）与框架面（402 冷却）双缺口，报废 attempt 属确定性可防。
  - 建议：①人工给 deepseek 账户充值或临时将其摘出候选链（402 期间每个换道 run 都白挨一枪）；②provider 候选环对 402 命中即冷却摘除该 provider 并跳过无效重派（确定性欠费重派必再死）；③自进化失败告警文案带 API 错误原文（402/429）而非仅「产物文件未写出」；④清账 9fa0cdd34d5e 与 609c08b04391（复核已由 evo-1795890821 救回闭环）。

- **API停滞十八窗回落至54.4分钟，code-review车道再越线但预算告警未落账**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：窗口内 8 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）3266.8 秒约 54.4 分钟纯墙钟等待，为十八窗序列（…76.8→75.8→63.8→54.4）的回落窗；code-review 车道当日累计 1932.8 秒（32.2 分钟）再越 30 分钟预算线，但本窗告警面零新增车道预算告警——「超线未落账」为本窗首现形态。零失败零金额损失，停滞全部在成功 run 内被编排层吸收。
  - 证据：车道级日汇总三行相加：code-fix 804.8s/4run、code-review 1932.8s/2run、evolution 529.2s/2run=3266.8s；抽 3 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）核对吻合（code-review-1795881796 stalls=18/max=271.0s、code-fix-1795888703 stalls=3/max=92.4s、evo-1795882707 stalls=2/max=291.9s）；台账最新 lane_stall（车道 API 停滞日累计超阈值告警）为 aa320095a4cb（11-27T09:57Z，lane=fast-track），本窗零新增；存量越线 info 告警 5 条全部 handled=False（a61ce1ab10e6 11-19、87034aec1b26 与 9c482cc956f2 11-22、1f021bb1ba97 11-23、aa320095a4cb 11-27——后两条系既往窗口登记遗漏，本窗实测补全）。
  - 调查评估：在夜审与 code-fix 台账修复批暴露。已核实事实：合计按车道日汇总相加重算、抽 3 档案逐项吻合；本窗单轮超 300 秒升级线样本为零（全窗最长 291.9s），api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）零出现与之吻合。code-review 车道越线（32.2>30 分钟）但预算告警未落账——摘要侧注记「已超 30 分钟阈值」与告警面沉默并存，原因未定（日桶口径/扫描节拍/去重键三假说并存，证据只到形态层不预设）；越线本身与 1795881796 的 429 限流段相关（既有「provider 拥塞候选」口径）。出口试验按 2026-11-14 修正口径（连续回升两窗才动）：63.8→54.4 回落，条件不成立。与存量关系：检测/记账/车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）持续生效。结论：回落留痕零代码动作；可行动面是 5 条过时 info 清账与越线漏拍核实。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径；人工批量清账 5 条已翻页 info 级预算告警；下窗核实 code-review 车道越线未落账是否复现（连续两窗超线无告警则按 lane_stall 告警的日桶/去重键查漏拍根因）。

### 失误
- （当日无）

### 可改进
- **daemon_errors升级面provider链失败误报第二例（5035139b），豁免注册表补全拖延再犯**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：两个自进化分析 run 死于 provider 402 后，daemon_errors 升级面（daemon 日志同错误指纹 10 分钟复现 2 次即升级 critical 的探测）把「provider 链失败」误判为 daemon 故障：告警 3117413dbd5e（critical）文案「建议检查根因并重启 daemon」——彼时按建议重启只会硬杀正在跑的复核 run（evo-1795890821）。这是同族第二例（上窗指纹 2bfb500f 同型告警已人工清账），豁免注册表补全建议拖延一窗即再产一条 critical 误导告警。
  - 证据：告警 3117413dbd5e（2026-11-28T18:28:54Z 创建，handled=False）description 原文「Fenix Harness 日志同错误（指纹 5035139b）在 10 分钟窗口内复现 2 次，建议检查根因并重启 daemon」；其源 ERROR 即两条「自进化分析 run 失败：产物文件未写出（CLI 退出异常 Exit code 1）」，而档案实证死因是 deepseek 402 Insufficient Balance、daemon 全程健康（同窗续跑与复核 run 正常收尾）；上窗同族告警 4139fed2e9fe（指纹 2bfb500f）本窗实测已人工清账（handled=True）。
  - 调查评估：在自进化复核车道两个 run 的 provider 失败暴露。已核实事实：告警原文、指纹、源 ERROR 与 402 真实死因（档案尾部）、上窗同族告警清账状态逐一度核。根因：daemon_errors 判据纯形态级（同指纹+频次+间隔），不区分「daemon 自身故障」与「provider 链失败的下游留痕」；admin-ops 域 admin-monitor 能力页已有自愈签名豁免注册表，上窗浪费#1 建议把「model-chain-unavailable 全链冷却」签名加入注册表未落地，本窗新指纹 5035139b 即再犯——同族两例（2bfb500f、5035139b）证实该签名族是高频误报源。结论：确定性可修的注册表边界补全，每拖一窗多产一条 critical 误导告警。
  - 建议：把「provider 链失败/全链冷却（402/429/model-chain-unavailable）」签名族加入 daemon_errors 升级面自愈豁免注册表（名单单源配置、注明自愈消费者是 provider 冷却过期加重派）；人工清账 3117413dbd5e 与上窗残余 e023cd996ad7、68400a7b5150。

- **蒸馏欠账第13天且对象前提被复核更正——两spec实际从未归档，处置应为先归档**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：蒸馏重试台账对两个 spec 的欠账催办进入第 13 天（窗末拍告警 7fc0d67b461f，major 级），归档知识页持续缺位；同时本窗复核更正了持续多窗的历史前提：两个欠账对象（evo-impl-worktree-preservation-refs、evo-scenario-exec-tree-isolation）实际从未归档（实测仍在 spec/changes/ 活跃区，spec/archive/ 无此二者），既往「两个已归档 spec 的知识蒸馏欠账」表述有误，人工「触发补蒸馏」的建议方向前提不成立。
  - 证据：告警 7fc0d67b461f（2026-11-29T16:03:34Z，「欠账超 24 小时未重试（1 条）：…（登记 2026-11-17，欠账 13 天）；升级为 major」，handled=False；前一拍 eae941df33c4 于 11-28T16:03Z）；重试状态文件 .fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-11-30；git log 窗内两 spec 零补账提交；ls 实测两 spec 名在 spec/changes/ 且 spec/archive/ 无匹配；复核自述（run evo-1795882707 复核 #5）「todo 前提已更正（两 spec 实际从未归档）」。
  - 调查评估：在蒸馏车道（归档件知识蒸馏）消费面暴露，属对 2026-11-27#可改进#1、2026-11-29#可改进#3 历史条目前提的显式更正（不回改历史原文）。已核实事实：催办拍、状态文件、零补账、两 spec 目录位置逐一度核。根因分层：知识蒸馏管线按设计消费归档件，两 spec 全勾后滞留活跃区未归档则蒸馏缺触发前置；台账 11-17 登记的失败欠账行持续催办，但对象未归档时「重试」无从发生——欠账的上游是归档欠账而非蒸馏通道本身。与存量关系：终局出口缺口的承接种子已恢复登记——上窗建议「重新登记终局出口种子」已执行，复核 #5 立项 distill-retry-ledger-terminal-exit 并以条目 ca76b8f7b18c 入 pending 队列（11-28T16:49Z 登记，等待接受闸门即用户在设置页点同意的人工环节）。结论：欠账本体第 13 天持续，处置方向按更正后前提修正为先归档。
  - 建议：①先归档两个全勾 spec（归档后蒸馏自然触发，欠账随之消解），而非人工补蒸馏；②随接受批次放行 distill-retry-ledger-terminal-exit（ca76b8f7b18c）落地「决定不重试行的终局出口+unrecognized_model 瞬态改判」，堵同类欠账永久空转；③催办文案按更正后前提改写（对象未归档时提示归档欠账而非重试）。

- **audit疑点欠账持续但提醒降频已落地，锚点悬空经复核多系跨仓误判与路径搬移**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，对知识真相源的周期巡检）17 条 escalated 疑点的人工仲裁欠账持续——仲裁登记文件 .fenix/knowledge_audit_arbitration.json 本窗再次实测不存在；但两个缓解面有实质进展：每日一拍聚合提醒已降频（本窗 git log 零 audit 聚合 todo 成对提交，todo 现文案自注「已降频为每周一拍、欠账仍在」）；11-28 落库的 13 条「锚点悬空」待人工发现经复核更正「实为 44 条且多系跨仓误判」，其中 UpdatePanel.tsx 一条本窗核实属组件搬移后的陈旧路径（文件在 settings/components/ 下真实存在）。
  - 证据：仲裁文件 ls 实测不存在；todo.md 2026-11-02 节现文案「17 条待人工仲裁（最长龄期 59 天）……（已降频为每周一拍、欠账仍在）」；窗内 spec/knowledge/ 提交仅体检留痕（13fecafcf、1d1db40fe）与 update 域知识页，零 audit 聚合提醒提交；复核自述（evo-1795882707 复核 #6）「锚点悬空实为 44 条且多系跨仓误判」并裁不立项（消费通道完整在位，knowledge_audit.py:913/:1157）；实测 core/dashboard/static/src/pages/activities/components/UpdatePanel.tsx 不存在而 core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx 存在（v0.2.20 提交 7fc5862b7 触及后者）——系 11-28 提交 c7e7c3161 把自动更新页签迁入设置页后知识页锚点未跟随。
  - 调查评估：在知识体检的人工消费面暴露，重述 2026-11-27#可改进#2、2026-11-29#可改进#4（部分好转+更正）。已核实事实：仲裁文件不存在、降频后提交序列、UpdatePanel 双路径、复核自述逐一度核。根因：仲裁只能人工按指纹登记（框架仅提醒与计数），用户侧未执行——欠账本体不动；锚点悬空的多数条目非真实悬空，而是体检锚点检查对跨仓路径（fenix-dsh-* 插件仓路径不在本仓）与行内简写（如 admin/arbiter、check/apply/status 非路径词）的误报。与存量关系：降频由在途 SPEC（evo-add-knowledge-audit-reminder-downfreq 等 audit 提醒面 spec 在 spec/changes/）实现，与复核「降频/接线两建议面均已由在途 SPEC 实现完毕」互证；误报判据修复的承接种子 knowledge-anchor-inline-shorthand-resolution（b4345461f7ab）已入 pending 队列。结论：提醒噪音半边已闭环，欠账本体与误报判据两线待动。
  - 建议：①人工一次性按 findings 台账 escalated 指纹在仲裁文件登记决定（降频后每周一拍提醒仍在，欠账不因降频消解）；②UpdatePanel.tsx 一条按实测把 auto-update.md 锚点改为 settings/components/ 路径即销账；③随接受批次放行 knowledge-anchor-inline-shorthand-resolution 修体检误报判据，把锚点类待发现的核查成本压到真实悬空子集。

- **告警尾账批量积压约16条，上窗清账动作未形成惯例**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：未处理告警尾账实测约 16 条挂账（不含本窗新产 3 条）：归档 spec 冻结类 2 条最长龄期（60b032af99b0 约 13.2 天、b1b142eb677a 约 12.9 天且 critical）——归档后其关联告警未联动闭合而滞留老化面；散件 WIP（主树未提交改动滞留）链上 4 条（f65493462940、aa6b451d461d 约 9.5 天；147a0eaa0ae4、9b42a5bacd66 约 1.2 天）；幻影成功自查 2 条（ed8a896db812、f5f1e198e70e 约 2.2 天，即摘要超期提醒 2 条本体）；车道预算越线 info 5 条（11-19 至 11-27）；code-fix 弃件留证 1 条（a6ee9f649d8b）；上窗断供链残余 2 条（e023cd996ad7、68400a7b5150）。人工面持续挂无效待办，超期提醒循环空转。
  - 证据：admin_alerts.json 逐条实测 handled=False 与 created 时刻（如上列）；对照组：上窗浪费#1 点名的 4139fed2e9fe（daemon_errors 误报）本窗实测 handled=True——清账动作发生过但仅覆盖单条未成惯例；其中归档冻结 2 条的机制缺口已有承接种子（alert-disposition-closure-linkage，条目 bff2ae6556ae，11-28T16:49Z 入 pending 队列）；另实测 pending 队列 11 条（存量 6 条最长约 2.2 天+本窗复核新登记 5 条）与 draft_failed 1 条（9de6313f00ef，11-25 登记，dsh-plugins 项目条目，草稿物化被 promotion lint 拒——modify 声明的 plugin-rollout 知识页主树不存在）挂账无重试。
  - 调查评估：合并重述 2026-11-27#可改进#3/#4、2026-11-29#可改进#2/#5/#6 的告警尾账半边（恶化：归档冻结类约 12→13 天、散件 WIP 约 9→9.5 天）。已核实事实：约 16 条告警 handled 状态与龄期逐一度核；本窗窗内新建未处理告警仅 3 条（2 条自进化失败升级+1 条 daemon_errors 误报），存量积压非本窗新增。根因：多数条目的底层问题已解（主树干净、断供已过、复核已救回、预算窗口已翻页），纯剩告警生命周期尾账；联动闭合机制（软删除联动已入库，归档/撤销/核销联动未落地）覆盖面缺口有种子承接。与存量关系：alert-disposition-closure-linkage（bff2ae6556ae）正对归档/撤销终态联动缺口，escalation-terminal-supersede-coverage（c1a2beb174b7）正对失效升级告警收口。结论：一次人工批量清账即可出清存量，机制面随种子立项；draft_failed 1 条是 11-17 窗「草稿失败无自动重试」缺口的又一存量实例（历史条目已滚窗，不重复立项仅留痕）。
  - 建议：人工批量清账约 16 条（底层问题均已解或已翻页，清账注记指向对应提交/救回 run）；随接受批次放行 alert-disposition-closure-linkage 与 escalation-terminal-supersede-coverage 两个机制种子；draft_failed 9de6313f00ef 按 11-17 窗建议补低频重试或人工处理后重新登记。

- **输出纪律观察窗首窗全面回落（正面信号，观察继续）**
  - 自进化：问题不成立 / 建议合理 / — 不需要
  - 影响：审查与修复车道输出纪律（agents/code-review.md、code-fix.md 于 11-27 落地的逐轮叙述性输出约束节）生效后首观察窗，纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）窗内零命中：唯一完整跑完的夜审 run 纯文本占比 4.0%（此前三连窗 50.5%-58.2%），code-fix 各 run 最高 24.3%、evolution 7.7%——全面回落，连续 3 轮无压降才转模型对照的止损判据远未达成。复发敞口随命中静默暂歇。
  - 证据：初筛离群本窗仅 1 行且为 duration 维（code-fix-1795888703 2858 秒，收尾自述 35 items 大批量修复的合法工作时长、停滞仅占 235.9 秒，非浪费）；档案终态 run_metrics 逐一度核：code-review-1795887232 turns=554/text_turns=22（4.0%）、code-fix-1795894083 69/284（24.3%）、1795888703 47/370（12.7%）、1795893813 22/43（轮数<100 不入选）、evo-1795890821 30/389（7.7%），model 均 glm-5.3-flash；失败 run code-review-1795881796 748/1678（44.6%）未过双条件线。
  - 调查评估：观察条目 2026-11-27#输出纪律观察#1 的首窗回访。已核实事实：全部 run 终态行占比与 model 字段按摘要+档案双源核对一致，命中静默使 code-review/code-fix 两车道连窗计数归零。归因注意：本窗压降与场景结构变化并存——1795887232 为 45 文件 13 批的分档审查（此前命中窗为 362 文件 43 批全仓审查），且 daemon 提示词装载时点与两个 code-review run 的先后未核实，一窗样本不足以把回落归因于纪律节生效；失败 run 的 44.6% 高位提示长跑被打断形态的占比仍偏高。结论：正面信号留痕，归因不预设，观察继续。
  - 建议：按止损判据继续观察 2 轮（连续 3 轮占比无压降才转模型版本对照）；下窗若再现 >50% 命中，先核实 run 的 scope 结构与 daemon 提示词装载时点（排除场景差异假说）再评估纪律节扩展。

## 2026-12-01

### 浪费
- **deepseek欠费402级联第二窗：换道撞余额连杀5run含Administrator唤起，台账修复批靠glm回退救回**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：拒绝 · 删除：是
  - 影响：候选链第二档 provider deepseek-flash（备用模型通道）账户余额耗尽（HTTP 402 Insufficient Balance）本窗再杀 5 个 run：台账修复 run code-fix-1795984792 的 glm 段 180 轮/23 分钟工作死于连接故障后，换道 deepseek 仅 20 秒即死 402 本轮报废；3 个自动重派（code-fix-1795986199/1795986211/1795986223）与 daemon_errors 升级唤起的 Administrator run（admin-global-1795986390）各 2 秒秒死于同一 402，Administrator 之死又触发孤儿看护升级人工。台账修复批靠 glm 候选回退救回（4 个 run 共 122 条发现处置全绿），交付零损失；实损为 1 个报废 glm 段（约 23 分钟/180 轮）加 4 个秒挂加 5 条告警链噪音，且 402 摘除建议连续第二窗未落地即再犯并扩大（上窗 3 例、本窗 5 例）。
  - 证据：5 个档案尾部终态链一致「result: API Error: 402 Insufficient Balance（带 request_id）→ error: Exit code: 1」，daemon 记 terminal=error（日志 run metrics 行实证，失败统计 5 与档案吻合零记账失真）；编排换道日志 2026-11-29T21:02:51Z「provider switched（车道候选环）: code-fix-1795984792 前候选=bigmodel.cn@glm-5.3-flash（原因=conn）→ 后候选=deepseek@deepseek-flash」；三个重派 21:03:22/33/45 每 11 秒一个全部直选 deepseek 秒死；告警 3bc055c0f48d（Administrator 处置中标记）后 admin-global-1795986390 于 21:06:32 秒死 402，21:26:31 告警 bfb153655e64（孤儿看护升级人工，「处置终态未收口需人工介入」）与 57262da80486（孤儿处置组升级）落账；救回面：code-fix-1795986514/1795989320/1795992904/1795995327 四 run 终态 model 均 glm-5.3-flash、合计 122 条发现处置全绿，台账修复提交 60 余条经 3 次 merge 合回主树（c454c7b4a、980020c8c、5322aee82）。
  - 调查评估：在 code-review 台账修复批（spec=code-review-fix）与 daemon 全局处置链暴露，重述 2026-11-30#浪费#1（恶化：3 例→5 例、新增 Administrator 唤起死+孤儿升级两层）。已核实事实：5 档案 402 原文与 request_id、换道与三重派时刻、admin 唤起秒死、孤儿升级链、4 个救回 run 的 glm 回退与 122 条处置成果逐一度核。根因分层：402 是账户欠费（确定性失败、不自愈），deepseek 欠费后仍留在候选链参与换道与重派——21:03 至 21:06 三分钟内 4 个 run 白挨同一枪，摘除/回退直到约 21:08 后续派发回落 glm 才实际发生；且 code-fix 车道的连续失败记忆未被 Administrator 车道共享（21:06:32 唤起仍直选 deepseek），跨车道无熔断记忆共享。与存量关系：上窗建议①（充值或摘除）未执行、②（402 命中即冷却摘除）未立项，spec/changes/ 无承接（本窗复核）；provider-models 域候选链 failover 与瞬断治理已入库但 402 无摘除语义（上窗已核实）。结论：确定性可防的运营+框架双缺口，第二窗复发证明单靠告警无法自愈。
  - 建议：重申并升级上窗建议：①人工给 deepseek 账户充值或临时摘出候选链（402 期间每个换道/重派 run 都白挨一枪）；②候选环对 402 命中即冷却摘除该 provider 并跳过无效重派，且熔断记忆跨车道共享（避免 Administrator 唤起再直选欠费通道）；③人工清账孤儿升级告警 bfb153655e64、57262da80486 及 daemon_errors 误报 d709cb0f9df5、6eeaf39fdf9f（402 已过、台账批已救回合回，底层信号无存活问题）。

- **API停滞十九窗回升至126.7分钟：夜审单run停滞101分钟创序列新高，11-28漏拍确认单日已翻页**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：窗口内 8 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）7602.6 秒约 126.7 分钟纯墙钟等待，为十九窗序列（…76.8→75.8→63.8→54.4→126.7）的回升第一窗且为 416.6 分钟之后的次高；大头是夜间全仓代码审查 run 单 run 停滞 6061.1 秒（101 分钟）占其 4.6 小时时长的 36.6%，创该 run 形态停滞序列新高（此前夜审最高 51.4 分钟）。零失败零金额损失，停滞全部在成功 run 内被编排层吸收，夜审交付完好（385/385 文件全覆盖、122 条发现）。
  - 证据：数据摘要第 6 节车道级日汇总三行相加：code-fix 1178.1s/5run、code-review 6061.1s/1run、evolution 363.4s/2run＝7602.6s；夜审 run code-review-1795968205 档案终态 run_metrics 逐字段核对吻合（duration_s=16577.8、turns=1564、latency_stalls=60、latency_max=337.2、latency_stall_total_seconds=6061.1、model=glm-5.3-flash），result 行自述「385/385 全覆盖、零坏行、findings 122 条（critical 1/major 5/minor 96/info 20）」；单轮超 300 秒升级线的样本仅夜审 1 个（337.2s），api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现，属 success 豁免面（曾停滞但正常完成的 run 不升级）设计内沉默；车道预算告警 71d71372fe88（lane_stall_daily_budget，车道 API 停滞日累计超阈值信号）2026-11-29T20:41:29Z 落账「lane=code-review, date=2026-11-29, total=6061s」。
  - 调查评估：在夜间审查车道暴露，停滞根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），不预设。已核实事实：合计按车道日汇总相加重算、夜审档案终态行逐字段吻合。上窗「code-review 车道越线但预算告警未落账」之谜部分解开：lane_stall_daily_budget 全部落账序列显示 date=2026-11-28 全天零落账（当天累计 1932.8s 超线确实漏拍）、date=2026-11-29 恢复正常落账（20:41:29Z）——漏拍确认单日现象且已翻页，上窗设定的「连续两窗超线无告警则查漏拍根因」条件不成立；11-28 单日漏拍根因未查（一条 info 告警未产生、窗口已翻页，降级留档不再追）。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 54.4 为回落、本窗 126.7 是回升第一窗，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作；编排救回痕迹仅 1 条（conn 换道，撞 402 见浪费#1）。结论：回升第一窗留痕，零代码动作；唯一可行动面是已翻页 info 预算告警清账（存量 5 条加本窗 1 条共 6 条全部 handled=False）。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；人工批量清账 6 条已翻页的 info 级车道预算告警（a61ce1ab10e6、87034aec1b26、9c482cc956f2、1f021bb1ba97、aa320095a4cb、71d71372fe88）；下窗若夜审停滞仍维持小时级量级，按 run_metrics 的 model 字段出夜审车道对照报告。

### 失误
- （当日无）

### 可改进
- **daemon_errors升级面provider失败误报第三例（指纹686b77d6），豁免注册表仅2签名拖延再犯**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：4 个死于 deepseek 402 的 run 失败 ERROR 被 daemon_errors 升级面（daemon 日志同错误指纹 10 分钟窗口复现即升级 critical 的探测）判为「复现 4 次」成 critical 告警并建议重启 daemon——彼时夜间审查 run code-review-1795968205 正在飞（4.6 小时长跑），按建议重启即杀夜审。这是同族第三例（11-27 指纹 2bfb500f、11-28 指纹 5035139b、本窗 11-29 指纹 686b77d6），豁免注册表补全建议拖延一窗即再产一条 critical 误导告警，两条本窗新告警至今 handled=False 挂账。
  - 证据：告警 d709cb0f9df5 与 6eeaf39fdf9f（daemon_errors signal/disposition 成对，2026-11-29T21:06:30Z 创建，handled=False）description 原文「Fenix Harness 日志同错误（指纹 686b77d6）在 10 分钟窗口内复现 4 次，建议检查根因并重启 daemon」；其源 ERROR 4 条全为「run 失败: claude CLI failed: Exit code: 1 | 0 rounds」形态，档案实证真实死因是 deepseek 402 Insufficient Balance、daemon 全程健康（同窗 4 个 glm run 正常收尾、夜审跑满 4.6 小时成功）；代码级实锤：core/admin_monitor.py:255 SELF_HEAL_ERROR_SIGNATURES（自愈签名豁免注册表，evo-daemon-errors-selfheal-exemption 交付）仅含 wip-overlap-precheck-escalate 与 promotion-lint-failed 两条签名，provider 链失败族不在列。
  - 调查评估：在 code-review 台账修复批 4 连败（402 下游留痕）暴露，重述 2026-11-30#可改进#1（恶化：第二例→第三例）。已核实事实：告警原文与指纹、源 ERROR 与 402 真实死因（档案尾部）、注册表签名清单（源码逐条读出）、daemon 健康对照（同窗救回 run）逐一度核。根因：daemon_errors 判据纯形态级（同指纹+频次+间隔），不区分「daemon 自身故障」与「provider 链失败的下游留痕」；上窗建议的「provider 链失败/全链冷却（402/429/model-chain-unavailable）签名族加入注册表」未落地，同族三例证实该签名族是高频误报源。与存量关系：豁免注册表机制本体（含命中审计计数与超限降级兜底）已入库且按设计工作，缺的只是签名条目补全，属边界补全非新能力。结论：确定性可修的小改，每拖一窗多产一条 critical 误导告警。
  - 建议：把「run 失败…provider 402/429/余额/quota」签名族加入 SELF_HEAL_ERROR_SIGNATURES（component=agent_runner、message_prefix 匹配「run 失败」类 ERROR，consumer 注明是 provider 冷却过期与候选环回退重派）；人工清账 d709cb0f9df5、6eeaf39fdf9f（daemon 健康、402 已过、台账批已救回）。

- **蒸馏欠账第14天两拍major落账：两spec仍未归档（上游欠账）、终局出口种子滞留pending队列**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：两个滞留活跃区的 spec（evo-impl-worktree-preservation-refs、evo-scenario-exec-tree-isolation）的知识蒸馏（归档件提炼知识页的车道）欠账进入第 14 天，窗内第 13/14 两拍 major 级催办告警落账均无人处置，知识页持续缺位；上游归档欠账未解（两 spec 实测仍在 spec/changes/ 活跃区、spec/archive/ 无此二者，「先归档」处置方向连续第二窗未执行），终局出口承接种子 ca76b8f7b18c 继续滞留 pending 队列等人工接受。
  - 证据：告警 7fc0d67b461f（2026-11-29T16:03Z，knowledge_distill_retry_stale 蒸馏重试台账欠账催办信号，欠账 13 天）与 009d0d808b11（2026-11-30T16:00Z，欠账 14 天）均 handled=False；重试状态文件 .fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-12-01（窗后第 15 拍已在途）；ls 实测两 spec 名在 spec/changes/ 且 spec/archive/ 无匹配；git log 窗内两 spec 零补账提交；承接种子 ca76b8f7b18c（蒸馏台账「决定不重试」行终局出口+unrecognized_model 瞬态改判）在 items.jsonl 实测 status=pending。
  - 调查评估：在蒸馏车道消费面持续暴露，重述 2026-11-30#可改进#2（恶化：第 13 天→第 14 天）。已核实事实：两拍催办、状态文件、两 spec 目录位置、零补账提交、种子状态逐一度核。根因同上窗更正后结论：两 spec 全勾后滞留活跃区未归档则蒸馏缺触发前置，欠账的上游是归档欠账而非蒸馏通道本身；台账「决定不重试」行无终局出口的缺口有种子承接但滞留待批。与存量关系：evo-fix-distill-retry-ledger-auto-close（已合入）范围外明文「不自动重试蒸馏」，缺口在其范围外；催办与 major 升级机制按设计工作。结论：人工一次动作（归档）即可让蒸馏自然触发消解欠账，持续空转纯因人工闭环未动。
  - 建议：①人工归档两个全勾 spec（归档后蒸馏自然触发，欠账随之消解）；②随自进化接受批次放行 ca76b8f7b18c 落地终局出口+瞬态改判，堵同类欠账永久空转。

- **告警尾账约20条积压且人工清账未成惯例：上窗16条仅清2条、新散件WIP闭环又添3条、升级告警同秒双条新形态**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：未处理告警尾账实测约 20 条挂账：上窗点名的约 16 条存量本窗仅清 2 条（68400a7b5150 孤儿升级 critical、3117413dbd5e daemon_errors 误报 critical），归档 spec 冻结类两条已满约 14 天（60b032af99b0 major、b1b142eb677a critical）；车道预算越线 info 5 条、幻影成功自查 2 条（满 72 小时）、散件 WIP 链 4 条、code-fix 弃件留证 1 条、断供链残余 1 条全部原样；本窗新散件 WIP 处置已闭环（收编提交入库）却又留 3 条 handled=False 尾账，且升级告警首次出现同指纹同秒双条落账新形态；自进化接受闸门（worth_spec 条目等用户点同意才物化为 SPEC 的人工环节）同步空转，pending 队列涨至 20 条（最老批次 2026-11-27T19:08 登记）加 draft_failed 1 条。「问题已解、告警不灭」模式持续复制，超期提醒循环空转。
  - 证据：admin_alerts.json 逐条实测 handled 状态：仍挂账存量含 60b032af99b0（2026-11-16T16:43Z 处置告警老化升级 warning）与 b1b142eb677a（同族 critical）满约 14 天；车道预算 info 5 条（a61ce1ab10e6、87034aec1b26、9c482cc956f2、1f021bb1ba97、aa320095a4cb）；幻影自查 2 条（ed8a896db812、f5f1e198e70e，即摘要超期提醒 2 条本体）；散件 WIP 链 f65493462940、aa6b451d461d（约 10 天）与 147a0eaa0ae4、9b42a5bacd66（约 2 天）；弃件留证 a6ee9f649d8b；断供残余 e023cd996ad7；本窗新链 3 条：ef60cb460fb3（Administrator 处置中标记）与 c48dde0be52a、5808ceb70aa0（散件 WIP 升级告警，2026-11-30T15:14:16Z 同指纹 a813f110d9d37093 同秒 .636/.746 双条落账）——而处置 run admin-fenix-harness-1796051414 已 resolved（choice_id=commit_stray_wip 散件 WIP 收编裁决）、收编提交 30b528fd4（docs/install.md 31 行修订）同分钟落库，主树净；pending 队列 20 条实测（items.jsonl），最老 4 条同批 2026-11-27T19:08 登记，draft_failed 1 条（9de6313f00ef，草稿物化被 promotion lint 拒）自 11-25 滞留。
  - 调查评估：合并重述 2026-11-30#可改进#4、2026-11-29#可改进#5/#6（恶化：归档冻结类约 12→14 天、散件 WIP 约 9→10 天、pending 16→20 条）。已核实事实：约 20 条告警 handled 状态与龄期、处置 run 终态与收编提交、pending/draft_failed 计数逐一度核；本窗清账动作发生过（2 条 critical）但未成惯例、未覆盖存量。根因分层：多数条目底层问题已解或已翻页，纯剩告警生命周期尾账——联动闭合机制（软删除联动已入库）未覆盖归档/撤销/核销/处置闭环终态，机制种子 bff2ae6556ae（归档撤销终态告警联动）与 c1a2beb174b7（失效升级告警收口）滞留 pending 队列；新形态「升级告警同指纹同秒双条」（c48dde0be52a/5808ceb70aa0）疑似升级扫描重复落账，根因未查（形态层，多假说：扫描双实例/重试落账）；接受闸门是设计内人工环节（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending），非调度故障。结论：一次人工批量清账+放行机制种子即可双线出清，持续空转纯因人工面未动作。
  - 建议：①人工批量清账约 20 条（底层问题均已解或已翻页，清账注记指向对应提交/救回 run，如散件 WIP 链注记 30b528fd4）；②在 dashboard 设置页自进化页签对 20 条 pending 批量裁决（优先放行 bff2ae6556ae、c1a2beb174b7、ca76b8f7b18c 三个机制种子），或打开 self_evolution.auto_accept 根除排队；③随下次同类事件核查升级告警同秒双条落账根因（扫描重复/重试落账两假说）。

- **audit仲裁欠账持续：17条escalated最老约62天、仲裁文件仍未创建，UpdatePanel真悬空锚点未修正**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）的 17 条待人工仲裁疑点零消费持续（与上窗持平），仲裁登记文件 .fenix/knowledge_audit_arbitration.json 再次实测不存在，最长龄期约 62 天（first_seen 2026-09-30）；11-28 落库的 13 条「锚点悬空」待人工发现仍零核查，其中上窗已核实的真悬空例 UpdatePanel.tsx（知识页代码锚点指向不存在路径）本窗复核仍未修正，知识矛盾悬置与锚点欠账双线零进展。
  - 证据：knowledge_audit_findings.json 实测 46 条：escalated 17（最老 first_seen 2026-09-30）、suspected 5、exempt 24；仲裁文件 ls 实测不存在；todo.md 2026-11-02 节现文案「17 条待人工仲裁……已降频为每周一拍、欠账仍在」（降频已生效、欠账不动）；spec/knowledge/domains/daemon-runtime/auto-update.md 第 33 行锚点仍指向 core/dashboard/static/src/pages/activities/components/UpdatePanel.tsx（实测不存在，activities/components/ 下仅 AdminRunModal.tsx 与 ChainPanel.tsx），而 settings/components/UpdatePanel.tsx 实测存在——v0.2.20 提交 7fc5862b7 迁移后锚点未跟随（上窗已核实结论，本窗复核原样）。
  - 调查评估：重述 2026-11-30#可改进#3、2026-11-29#可改进#4（持续，龄期约 59→62 天）。已核实事实：findings 计数与最老龄期、仲裁文件不存在、UpdatePanel 双路径、降频后提醒序列逐一度核。根因同前：仲裁与锚点修正只能由人工按指纹执行（框架仅负责聚合提醒与龄期计数），用户侧持续未执行，属人工闭环缺失非框架缺陷；降频改造已落地使提交噪音止住，但欠账本体不因降频消解。与存量关系：体检与提醒机制按设计工作；体检误报判据（跨仓路径/行内简写误报）修复种子 b4345461f7ab（knowledge-anchor-inline-shorthand-resolution）滞留 pending 队列；UpdatePanel 一条是 13 条锚点悬空中少数的真悬空（其余多为跨仓误判），按实测改一行锚点即销账。结论：双线零进展，人工一次登记+一处锚点修正即可大头出清。
  - 建议：①人工一次性按 findings 台账 17 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后提醒即停；②把 auto-update.md 第 33 行 UpdatePanel.tsx 锚点改为 settings/components/ 路径销账；③随接受批次放行 b4345461f7ab 修体检误报判据，把锚点核查成本压到真悬空子集。

- **幻影成功分类缺口持续开放但本窗零新例：402五败全被正确记error，上窗2条自查告警挂满72小时**
  - 自进化：问题不成立 / 建议不合理 / — 不需要
  - 影响：死于 API 错误的 run 被收尾链按结果行存在记成 success 的分类缺口（幻影成功）本窗零新例——5 个 402 失败 run 全部被正确记 terminal=error 并进入失败统计（失败: 5 与档案逐一吻合），记账面工作正常；但 runner.py 的 synthetic（CLI 断流合成占位消息）判别仍仅覆盖「Request timed out」单轮超时通道，「exit_code≠0 且尾部 assistant 为 <synthetic> 改记 failed」的收尾分类连续第十窗未落地，上窗 2 条自查告警（self_review_phantom_failure，自省分类疑幻影失败信号）挂满 72 小时无人消费（即摘要超期提醒 2 条本体）。修复缺位下每次 provider 收尾密集期复发都会再污染成功统计且新增老化告警。
  - 证据：本窗 5 个失败 run（admin-global-1795986390、code-fix-1795984792/1795986199/1795986211/1795986223）日志 run metrics 行实测 terminal=error（抽 2 个逐字核对，failure 统计 5 与档案数吻合）；代码级复核：core/agent_runner/runner.py:632 的 synthetic 判别 docstring 仅载「result 文本含 CLI 合成的 Request timed out（synthetic 超时文本）」单通道，无 402/通用 synthetic 收尾分类；告警 ed8a896db812 与 f5f1e198e70e（2026-11-27T16:02Z 创建，分别指向两个 fast-track 秒挂 impl run）handled=False 满约 72 小时；窗内零 429 死亡、零幻影自查新告警。
  - 调查评估：重述 2026-11-29#可改进#1（缺口持续、本窗零复发属 provider 形态差异非防线生效）。已核实事实：5 失败 run 终态记账正确、runner.py 判别面代码、两告警龄期逐一度核。根因同前九窗：收尾分类以结果行存在为主判据，不交叉核验 exit_code 与尾部 synthetic 标记——本窗 402 死亡恰好都带 error 行所以被正确归类，而 429 死亡带 result 行的形态（11-13 窗 3 例、11-27 窗 2 例实锤）仍会被记 success。与存量关系：该修复在前窗自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码；grep spec/changes/ 无承接 proposal（本窗复核）。结论：确定性可修的小改，记账正确性不应依赖死亡形态恰好带 error 行。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed 或 partial」小改，使失败统计不依赖自查信号兜底；两条存量告警（ed8a896db812、f5f1e198e70e）比照先例清账（指向的两个 run 零成本零轮次、产物无损失，核对后即可销账）。

- **输出纪律观察窗第二窗全面回落且幅度更大（正面信号，观察继续）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：审查与修复车道输出纪律（agents/code-review.md、agents/code-fix.md 的逐轮叙述性输出约束节，11-27 落地）生效后第二观察窗，纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）窗内零命中：夜审 run 纯文本占比仅 6.6%（此前命中窗 44.6%-58.2%），code-fix 四个大批量台账修复 run（331-445 轮）占比 10.8%-15.1%，evolution 两个 run 30.7%/11.6%，无任何 run 过双条件线；摘要初筛离群零行与档案复核一致。连续 3 轮无压降才转模型对照的止损判据远未达成。
  - 证据：档案终态 run_metrics 逐一度核：code-review-1795968205 text_turns=103/1564（6.6%）；code-fix-1795986514 50/394（12.7%）、1795989320 41/380（10.8%）、1795992904 67/445（15.1%）、1795995327 36/331（10.9%）；evo-1795969072 138/449（30.7%）、evo-1795975728 38/329（11.6%）；model 均 glm-5.3-flash（含换道 deepseek 失败段外的全部成功段）。
  - 调查评估：观察条目 2026-11-30#可改进#5 的第二窗回访。已核实事实：全部 7 个成功 run 的占比与 model 字段按档案双源核对一致，两车道连窗命中计数维持归零。归因注意：本窗压降与场景结构变化并存——台账修复批（发现处置）与上窗命中形态（台账修复+分档审查）相近但提示词装载时点未逐 run 核实；夜审 1564 轮仅 6.6% 纯文本与其 47 分片聚合形态相关，一窗一对照组仍不足把回落完全归因于纪律节生效。结论：第二窗全面回落，正面信号增强，按止损判据观察继续；本条为走势留痕，零代码动作。
  - 建议：按止损判据继续观察第 3 轮：若再现 >50% 命中，先核实该 run 的 scope 结构与 daemon 提示词装载时点（排除场景差异假说）再评估纪律节扩展；若连续 3 轮无压降维持，则按 planner-plan-output-discipline 止损规则结束观察、判机制有效并考虑把能力页基线更新。

## 2026-12-02

### 浪费
- **API停滞二十窗回落至23.0分钟次低位，夜审14.3分钟三车道零越线**
  - 自进化：问题不成立 / 建议合理 / — 不需要
  - 影响：窗口内 5 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）1378.1 秒约 23.0 分钟纯墙钟等待，为二十窗序列（…75.8→63.8→54.4→126.7→23.0）的次低位（仅高于 11-20 窗 18.6）；三车道日累计全部低于 30 分钟预算线、零预算告警，零失败零金额损失。
  - 证据：数据摘要第 6 节车道级日汇总三行相加 code-fix 198.8s/2run、code-review 857.8s/1run、evolution 321.5s/2run＝1378.1s；抽 5 个停滞 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）原值核对吻合：夜间审查 run code-review-1796054416 stalls=11/max=93.9s/total=857.8s、code-fix-1796061908 stalls=2/max=65.5s、code-fix-1796067011 stalls=1/max=68.2s、自进化复核 evo-1796061963 1 次 101.7s、evo-1796062865 3 次 219.8s；全窗最长单轮 101.7 秒低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）零出现与之吻合。
  - 调查评估：在夜间审查与 code-review 台账修复批两车道暴露。已核实事实：合计按车道日汇总相加重算、5 run 档案终态行逐项吻合；provider 面平静（窗口内 provider switched 换道日志零出现，末次换道停在 11-29T21:02Z，零 402 事件）。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 126.7 为回升第一窗、本窗 23.0 即回落，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作且本窗三车道零越线。结论：有利走势留痕，零代码动作；唯一可行动面是已翻页 info 预算告警清账（实测 7 条全部 handled=False）。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；人工批量清账 7 条已翻页的 info 级车道预算告警（a61ce1ab10e6、5ddc00ab227a、87034aec1b26、9c482cc956f2、1f021bb1ba97、aa320095a4cb、71d71372fe88，实测全部 handled=False，其中 5ddc00ab227a 系 11-17 越线件、既往窗口清单漏点名本窗实测补全）。

### 失误
- （当日无）

### 可改进
- **夜审纯文本占比反弹至49.2%，纪律节code-review半边正面信号被证伪**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：夜间全仓审查 run 父进程终态计量的纯文本轮（无工具调用的模型回复轮）占比 49.2%，较前两个观察窗（4.0%、6.6%）数量级反弹、回到纪律节落地前基线（50.5%-58.2%）下沿，差 0.8 个百分点未触发初筛双条件线（轮数>100 且占比>50%）——输出纪律（agents/code-review.md 的逐轮叙述性输出约束节）在 code-review 车道的正面信号被第三观察窗证伪；code-fix 车道同窗保持低位。复发敞口为夜审每窗约千轮无工具调用轮次的 token 空耗。
  - 证据：code-review-1796054416（12-01 夜审，2.08 小时 2309 轮）档案终态 run_metrics turns=2309/text_turns=1136/model=glm-5.3-flash；同口径对照 11-30 窗 code-review-1795887232（554 轮 4.0%）、12-01 窗 code-review-1795968205（1564 轮 6.6%）；本窗 scope 387 文件全仓（result 自述 387/387 全覆盖、通过最终对账）与历史命中窗（362/385 文件全仓）同型；夜审起跑时活跃 daemon 进程于 11-30T06:29Z 启动、晚于纪律节落地（11-27 提交），agents/code-review.md 纪律节实测在位——排除「提示词未装载」假说；code-fix-1796061908 69/466（14.8%）、code-fix-1796067011 40/388（10.3%）保持低位。
  - 调查评估：观察条目（2026-11-30#可改进#5、2026-12-01#可改进#6）第三窗回访，结论反转。已核实事实：占比与 model 字段按档案终态行核对一致，提示词装载时点与 scope 结构差异两假说均已排除。归因未定、多假说并存：全仓审查轮数与占比正相关（1564 轮 6.6% vs 2309 轮 49.2%，样本 2 个不足裁决）、模型输出行为漂移波动、纪律节对全仓审查父 run 编排形态结构性无效（该节按压缩逐轮叙述设计，批派发叙述可能不在约束面覆盖）。与存量关系：evo-add-review-lane-text-turn-convergence 已归档入库（11-27）；收敛试验承接种子 4e6e5ed0007d 已从 items 台账消失（见本窗接受闸门条目），模型对照通道无承接。结论：code-review 半边按止损判据（连续 3 轮占比无压降才转模型版本对照）尚差一窗（前两窗有压降），code-fix 半边维持正面；code-review 与 code-fix 同批装载同模型而占比分化 3-5 倍，指向形态差异而非模型行为。
  - 建议：下窗夜审若全仓审查占比仍 ≥45%，按止损判据对 code-review 车道转模型版本对照处置（按 run_metrics 的 model 字段出对照报告），不在提示词层继续迭代；code-fix 半边维持观察；随接受批次重建收敛试验承接（原种子已被清理删除）。

- **蒸馏欠账第15天：窗内第14拍落账、两spec仍未归档（恶化）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：两个滞留活跃区的全勾 spec（evo-impl-worktree-preservation-refs、evo-scenario-exec-tree-isolation）的知识蒸馏（归档件提炼知识页的车道）欠账进入第 15 天，窗内第 14 拍 major 级催办落账（本窗唯一 admin 信号）、窗后第 15 拍已在途，归档件知识页持续缺位；上游归档欠账连续第三窗未执行，欠账本体持续空转。
  - 证据：告警 009d0d808b11（knowledge_distill_retry_stale 蒸馏重试台账欠账催办信号，11-30T16:00:48Z，「登记 2026-11-17，欠账 14 天，升级为 major」）与 5548018900f3（12-01T16:02:16Z 落账，欠账 15 天，恰在窗界外 1 分钟）；重试状态文件 .fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-12-02；ls 实测两 spec 仍在 spec/changes/ 活跃区、spec/archive/ 无匹配；git log 窗内两 spec 零归档与补账提交；终局出口承接种子 ca76b8f7b18c（蒸馏台账「决定不重试」行终局出口+unrecognized_model 瞬态改判）实测仍 pending。
  - 调查评估：重述 2026-12-01#可改进#2、2026-11-30#可改进#2（恶化：14→15 天）。已核实事实：催办拍、状态文件、目录位置、零提交、种子状态逐一度核。根因同上窗更正后结论：两 spec 全勾后滞留活跃区未归档则蒸馏缺触发前置，欠账的上游是归档欠账而非蒸馏通道本身。与存量关系：evo-fix-distill-retry-ledger-auto-close（已合入）范围外明文「不自动重试蒸馏」，缺口在其范围外；催办与 major 升级机制按设计工作。结论：人工一次归档动作即可让蒸馏自然触发消解欠账，持续空转纯因人工闭环未动。
  - 建议：①人工归档两个全勾 spec（归档后蒸馏自然触发，欠账随之消解）；②随自进化接受批次放行 ca76b8f7b18c 落地终局出口+瞬态改判，堵同类欠账永久空转。

- **自进化接受闸门空转5天pending涨至24条，两类承接种子窗口内蒸发**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 5 天无接受批次，pending 队列从 20 条涨至 24 条、最老批次 11-27T19:08（5.0 天）；多窗建议的两类承接种子（quality-gates 写侧校验 deb14643f2be、纯文本收敛试验 4e6e5ed0007d）在本窗窗口内从条目台账与草稿目录双双蒸发，缺口回到无承接状态——同型蒸发已被复核车道复核立项，保护 SPEC 已实现合回但仍滞留活跃区，蒸发机制疑未根治。
  - 证据：.fenix/evolution/items.jsonl（自进化条目台账）实测 pending 恰 24 条（上窗 20），最老 4 条同为 2026-11-27T19:08 登记；窗口内新登记 pending 4 条（1352d24574b1 上窗自省 402 条目、3cc0fdd2f32a 散件升级不收口、a2b86beee926 内容草稿型散件再生、ffa488ef0553 daemon_errors 误报第三例）；deb14643f2be 与 4e6e5ed0007d 在台账中仅存于历史条目正文引用（第 65/38 行），条目本体与 .fenix/evolution/drafts/ 草稿目录均无匹配；git log 窗内零 spec 物化提交（仅 227a827e8 自进化标记回写）；复核条目 b9d8df81fd12（保留清理删除承接种子 pending、接受闸门停滞 10 天）裁 worth_spec=True 立项 evo-evolution-item-retention-pending-quota——该 SPEC 已实现合回（merge 提交 c3c257daa、tasks 全勾 213660e8e、pending 配额豁免与 deleted_pending 计数测试 1d07180de）且知识已蒸馏入库，仍滞留 spec/changes/ 活跃区未归档。
  - 调查评估：重述 2026-12-01#可改进#3 的接受闸门半边（恶化：20→24 条、两种子蒸发）。已核实事实：pending/drafts 计数、种子本体与草稿目录消失、窗内零物化提交、保护 SPEC 实现与归档状态逐一度核。根因分层：接受闸门是设计内人工环节（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；种子蒸发与现行「pending 有界配额保护」规则的关系未定——两种子消失发生在保护实现（11-28 合回）之后，若 pending 配额上限小于当前队列规模（24 条）则属「有界」设计内的配额外清理，若保护未覆盖该形态则属失守，两假说并存、删除动作的 deleted_pending 留痕未核实，不预设。与存量关系：机制修复件（evo-evolution-item-retention-pending-quota）已就绪未归档，其规则尚未入真相源生效链。结论：机制面修复件滞留活跃区、人工面零动作，双线空转；quality-gates 写侧校验缺口（11-16 窗五条存量告警仍挂）随种子蒸发回到无承接。
  - 建议：①在 dashboard 设置页自进化页签对 24 条 pending 批量裁决（优先放行 bff2ae6556ae 归档撤销终态告警联动、c1a2beb174b7 失效升级告警收口、ca76b8f7b18c 蒸馏终局出口三个机制种子），或打开 self_evolution.auto_accept 根除排队；②归档已实现全勾的 evo-evolution-item-retention-pending-quota 使保护规则入真相源，并核实 24 条 pending 下 deleted_pending 留痕与配额设定，确认两种子蒸发通道（配额外清理或保护失守）后重新登记 quality-gates 写侧校验与纯文本收敛两缺口。

- **告警尾账约18条原样：上窗仅清402链2条，车道预算info存量实测7条（持续）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：上窗点名的约 20 条告警尾账本窗仅清 2 条（均为 deepseek 402 链），其余约 18 条原样且龄期继续累积：归档 spec 冻结类两条已满约 16 天（其一 critical）、散件 WIP（主树未提交改动滞留的处置链）旧两条约 11.7 天、幻影自查 2 条 4 天、车道预算越线 info 存量实测 7 条（较上窗点名 6 条新增补全 1 条 11-17 越线件）。「问题已解、告警不灭」模式持续，人工清账仍未成惯例。
  - 证据：已清 2 条实测：d709cb0f9df5（daemon_errors 指纹 686b77d6 误报 signal，11-30T21:16 清）与 bfb153655e64（孤儿处置组升级 escalation，11-30T21:31 清）；仍挂实测 handled=False：60b032af99b0 与 b1b142eb677a（已归档 spec evo-fix-self-review-window-gap 的处置告警老化升级 warning/critical，11-16 创建）、6eeaf39fdf9f（同指纹 686b77d6 daemon_errors 误报 critical）与 57262da80486（孤儿处置组升级）、f65493462940/aa6b451d461d（11-20 散件 WIP 处置链）+9b42a5bacd66/147a0eaa0ae4（11-28 docs 批）+ef60cb460fb3/c48dde0be52a/5808ceb70aa0（11-30 install.md 批，其中后两条为同指纹同秒双条形态）、车道预算 info 7 条（a61ce1ab10e6、5ddc00ab227a、87034aec1b26、9c482cc956f2、1f021bb1ba97、aa320095a4cb、71d71372fe88）、code-fix 弃件留证 a6ee9f649d8b、断供链残余 e023cd996ad7。
  - 调查评估：重述 2026-12-01#可改进#3、2026-11-30#可改进#4（部分好转+持续）。已核实事实：上窗约 20 条点名的告警 handled 状态与 handled_at 逐一度核，402 链 4 条建议中 2 条已清、另 2 条（6eeaf39fdf9f/57262da80486）仍挂；5ddc00ab227a（11-17 车道预算越线 info）系既往窗口清单漏点名、本窗台账实测补全。根因同前：多数条目底层问题已解或已翻页，纯剩告警生命周期尾账；联动闭合机制种子（bff2ae6556ae 归档撤销终态联动、c1a2beb174b7 失效升级收口）滞留 pending 队列，人工清账节奏持续慢于老化节奏。与存量关系：散件 WIP「升级已解不收口」形态已被复核车道立 pending 条目（3cc0fdd2f32a）承接，本条不重复立项机制面。结论：一次人工批量清账即可出清存量，机制面随种子立项。
  - 建议：人工批量清账约 18 条存量告警（底层问题均已解或已翻页，清账注记指向对应提交/救回 run，如散件 WIP 链注记 30b528fd4、4817b1c0d）；随接受批次放行 bff2ae6556ae 与 c1a2beb174b7 两个机制种子。

- **audit仲裁欠账持续：17条escalated约63天、仲裁文件未建、UpdatePanel锚点未修**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（对 spec/knowledge 规则冲突与过期项的周期巡检）的 17 条待人工仲裁疑点零消费持续，仲裁登记文件再次实测不存在，最老疑点龄期约 63 天（first_seen 2026-09-30）；11-28 落库的锚点悬空待人工发现仍零核查，其中已核实的真悬空例 UpdatePanel.tsx 锚点本窗复核仍未修正，知识矛盾悬置与锚点欠账双线零进展。
  - 证据：仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）ls 实测不存在；findings 台账 .fenix/knowledge_audit_findings.json 实测 17 条 escalated（与上窗持平）；spec/knowledge/domains/daemon-runtime/auto-update.md 第 33 行锚点仍指向 core/dashboard/static/src/pages/activities/components/UpdatePanel.tsx（实测不存在），而 core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx 实测存在（v0.2.20 迁移后锚点未跟随）；降频改造生效后窗内零 audit 聚合提醒提交（每周一拍节拍）。
  - 调查评估：重述 2026-12-01#可改进#4（持续，龄期约 62→63 天）。已核实事实：仲裁文件存在性、findings 计数、锚点双路径、提醒序列逐一度核。根因同前：仲裁与锚点修正只能由人工按指纹执行（框架仅负责聚合提醒与龄期计数），用户侧持续未执行，属人工闭环缺失非框架缺陷；降频改造已落地使每日提交噪音止住，欠账本体不因降频消解。与存量关系：体检与提醒机制按设计工作；体检误报判据（跨仓路径/行内简写误报）修复种子 b4345461f7ab（knowledge-anchor-inline-shorthand-resolution）滞留 pending 队列；UpdatePanel 一条是锚点悬空中少数的真悬空，按实测改一行锚点即销账。结论：双线零进展，人工一次登记+一处锚点修正即可大头出清。
  - 建议：①人工一次性按 findings 台账 17 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架检查点自动消费后提醒即停；②把 auto-update.md 第 33 行 UpdatePanel.tsx 锚点改为 settings/components/ 路径销账；③随接受批次放行 b4345461f7ab 修体检误报判据，把锚点核查成本压到真悬空子集。

- **daemon_errors豁免注册表仍2签名，provider失败签名族缺口第三窗未落地**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：daemon_errors 升级面（daemon 日志同错误指纹 10 分钟窗口复现即升级 critical 的探测）的自愈签名豁免注册表实测仍仅 2 条签名，provider 链失败签名族（402/429/全链冷却）补全建议连续第三窗未落地；上窗第三例误报 critical 告警仍挂账。本窗零 provider 失败零新例，缺口未复发属 provider 面平静非防线生效，402 类事件复发时每窗多产一条建议重启 daemon 的 critical 误导告警。
  - 证据：core/admin_monitor.py 的 SELF_HEAL_ERROR_SIGNATURES（自愈签名豁免注册表，evo-daemon-errors-selfheal-exemption 交付）实测仅含 wip-overlap-precheck-escalate 与 promotion-lint-failed 两条签名；窗口内该文件唯一提交 d09229c96（code-fix 批 wave 1，12 条台账条目修复）未触及注册表；告警 6eeaf39fdf9f（11-29T21:06Z，daemon_errors signal/disposition 成对的 disposition 条目，「指纹 686b77d6 复现 4 次，建议检查根因并重启 daemon」）handled=False，同期 daemon 全程健康（夜审跑满 2.08 小时成功、同窗 glm run 正常收尾）。
  - 调查评估：重述 2026-12-01#可改进#1、2026-11-30#可改进#1（持续；同族三例 2bfb500f/5035139b/686b77d6，前两条已人工清账、第三例挂账）。已核实事实：注册表签名清单逐条读出、窗口内提交清单核对、告警状态逐一度核。根因同前：升级判据纯形态级（同指纹+频次+间隔），不区分「daemon 自身故障」与「provider 链失败的下游留痕」；豁免注册表机制本体（含命中审计与超限降级兜底）已入库且按设计工作，缺的只是签名条目补全，属既有交付面的边界补全非新能力。结论：确定性可修的小改，每拖一窗多一条 critical 误导告警敞口。
  - 建议：把「run 失败…provider 402/429/余额/quota」签名族加入 SELF_HEAL_ERROR_SIGNATURES（component=agent_runner、message_prefix 匹配「run 失败」类 ERROR，consumer 注明自愈消费者是 provider 冷却过期与候选环回退重派）；人工清账 6eeaf39fdf9f、57262da80486（daemon 健康、402 已过、台账批已救回）。

## 2026-12-03

### 浪费
- **deepseek欠费402级联第三窗：11run失败，夜审glm段8297秒整轮报废**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：deepseek-flash（备用模型通道）账户欠费（HTTP 402 Insufficient Balance）本窗连杀 11 个 run：夜间全仓审查主 run 的 glm 段 8297 秒（2.3 小时）1003 轮工作于换道后整轮报废，为该族三窗以来最大单笔损失；其余 10 个 run 全部 2 秒秒挂零产出。编排层全数救回、交付零损失，实损为 1 个报废 glm 段加约 80 分钟内 10 个白挨 402 的派发与 5 条告警链噪音。这是 402 级联第三窗（11-28 窗 3 例、11-29 窗 5 例、本窗 11 例），逐窗恶化。
  - 证据：11 个失败 run 档案（.fenix/runs/archive/）尾部逐一核实形态一致「result: API Error: 402 Insufficient Balance（带 request_id）→ error: Exit code: 1」、run_metrics model=deepseek-flash、duration 约 2 秒 turns=1：code-review-1796140901/1796149500/1796150701/1796151001/1796154003、code-fix-1796149753/1796149765/1796149776、evo-1796148448/1796149952、admin-global-1796149800（Administrator 唤起 run）。夜审主 run 1796140901 的 glm 段终态 run_metrics：duration_s=8297.09、turns=1003、latency_stalls=19、latency_max=278.4、latency_stall_total_seconds=2214.5。编排换道日志 4 条均为 429 触发：18:19:59Z/18:29:03Z/18:40:18Z/19:36:27Z「provider switched（车道候选环）前候选=bigmodel.cn@glm-5.3-flash（原因=429）→ 后候选=deepseek@deepseek-flash」，换道后 2 秒即撞 402。救回面：code-review-1796154304 以 writeoff_resume（writeoff 锚续审，只补剩余覆盖）成功复核 147/147 文件、104 条发现；台账修复批 9 个 code-fix run 全部 glm-5.3-flash 回退成功，合计处置约 275 条台账条目（窗口内 148 个台账修复/merge 提交）；evo 水位不推进由下轮 evo-1796150252 幂等去重补齐复核 10 条（恰为缺失的 10 条）。
  - 调查评估：在夜间审查、code-review 台账修复批与自进化复核三车道并发收尾期暴露（12-01T18:19-19:40Z）。已核实事实：11 个失败档案 402 原文与 request_id、夜审主 run glm 段计量、4 次 429 换道时刻、续审 writeoff_resume 挂接（ratelimit_redispatch 事件 redispatch_of=code-review-1796151001）、9 个救回 run 的 glm 回退与 evo 下轮补齐，逐一度核。根因分层：起点是 bigmodel 429 账户级限流（候选环换道属 provider-models 域限流治理的设计内行为），但换道目标 deepseek 欠费未充值未摘除——429 换道必撞 402、重派直选 deepseek 也必死（code-fix 三连 11 秒一个全灭、Administrator 唤起同灭），候选环对 402 无冷却摘除语义、熔断记忆不跨车道共享。与存量关系：402 摘除建议（11-30#浪费#1、12-01#浪费#1）连续第三窗未落地，spec/changes/ 活跃区无 402 冷却承接（evo-provider-fallback-dispatch-gate 是 11-09 回落角色凭据预检承接、tasks 全勾滞留活跃区，不覆盖 402）；stderr_tail 显示的 unrecognized_model（CLI 不识别模型名警告）是伴生噪音非死因，死因 402 有档案 result 行实锤。 Administrator 处置中标记 e348d75f50f0（run 秒死后滞留）与孤儿看护未再升级（升级告警仅 evo 失败 2 条且已收口）。结论：确定性可防的运营+框架双缺口第三窗复发，交付零损失全靠救回链（writeoff 续审、glm 回退、幂等补齐）按设计工作。
  - 建议：①人工给 deepseek 账户充值或临时将其摘出候选链（402 期间每个换道/重派 run 都白挨一枪）；②候选环对 402 命中即冷却摘除该 provider 并跳过无效重派，熔断记忆跨车道共享（避免 Administrator 唤起再直选欠费通道）；③人工清账 4 条 402 链告警（9c7e6a0a2ee4 与 6eeaf39fdf9f 的 daemon_errors 误报 critical、57262da80486 孤儿处置组升级、e348d75f50f0 处置中标记滞留）。

- **API停滞廿一窗回升至101.6分钟，高度集中于429限流时段**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 13 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）6094.0 秒约 101.6 分钟纯墙钟等待，为廿一窗序列（…54.4→126.7→23.0→101.6）的回升第一窗；code-review 车道当日累计越 30 分钟预算线并落账新告警。零失败零金额损失（停滞 run 中 9 个最终成功收尾），损失面全在墙钟。
  - 证据：数据摘要第 6 节车道级日汇总三行相加：code-fix 1625.9s/7run、code-review 4259.7s/4run（摘要自注已超 30 分钟阈值）、evolution 208.4s/2run＝6094.0s；抽夜审主 run code-review-1796140901 终态 run_metrics 原值核对吻合（latency_stalls=19、latency_max=278.4s、latency_stall_total_seconds=2214.5s）；车道预算告警 8af88301b38b（lane=code-review 当日累计 2215s 超阈值 30 分钟）2026-12-01T18:20Z 落账、handled=False。时间相关性：4 条 provider switched 换道日志（原因全为 429）落在 18:19-19:36Z，与停滞最重的 code-review 车道时段重合。
  - 调查评估：在夜间审查与台账修复批两车道暴露。已核实事实：合计按摘要聚合行口径相加（终态指标行无 total 字段，与历窗同口径转引），抽 1796140901 档案终态行逐字段吻合。本窗新旁证：停滞最重的时段与 bigmodel 429 限流窗（18:19-19:36Z）高度重合——限流重试等待把往返拉长的机制与「provider 限流/拥塞」假说方向一致，但样本一窗、单因不可裁决，沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，既有留痕）不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 23.0 为回落、本窗 101.6 是回升第一窗，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作且本窗真实落账；车道预算越线 info 告警存量 6 条全部 handled=False 持续积压（见可改进#2）。结论：回升第一窗留痕，零代码动作；唯一新增信息是停滞-限流时段重合的旁证留痕。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；若下窗再现回升则按 run_metrics 的 model 字段出停滞-限流时段对照报告；人工批量清账 6 条已翻页的 info 级车道预算告警（87034aec1b26、9c482cc956f2、1f021bb1ba97、aa320095a4cb、71d71372fe88、8af88301b38b）。

### 失误
- （当日无）

### 可改进
- **[arbiter:expand-h] arbiter 存量回扫入口对链终点=arbiter-escalated 的 pending 告警缺不回派抑制（daemon 重启后重复唤起同因调查）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：每次重启 daemon，链终点=arbiter-escalated 的 pending 告警被回扫重新派发 arbiter 重复调查（本次第 3 次，单次成本 1.6-3.2 USD）；同签名告警人工未消费前每次重启都复发；arbiter 复现配额耗尽后回扫入口仍可绕过升级面失效风险
  - 证据：.fenix/logs/fenix-harness.log 两行互证：05:43:29.343「链终点件抑制 arbiter 回派（自环守卫，停留人工裁决面）: sig=expand-help-docs-coverage-ux::verify_fail_escalation alert=255b48b5d4c8 endpoint=arbiter-escalated」；05:48:39.321「arbiter 触发入队（单飞串行）: sig=…::verify_fail_escalation alert=255b48b5d4c8 source=startup」（重启后存量回扫派发本 run 1796276919）；归档 run arbiter-…-1796275619/-1796276209 两份同因裁决在案；触发 run_id=arbiter-expand-help-docs-coverage-ux-1796276919（签名 expand-help-docs-coverage-ux::verify_fail_escalation，来源 startup）
  - 调查评估：触发信号 verify_fail_escalation（spec=expand-help-docs-coverage-ux）：'expand-help-docs-coverage-ux' 升级闸门连续失败第 3 轮，已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：存量回扫候选筛选复用链终点件不回派守卫（endpoint_kind=arbiter-escalated 的 pending 告警回扫跳过或降级为告警面板提醒）；或回扫派发前查同签名近期 arbiter ruling 台账做防抖（对齐 escalation-chain 的 last_rescue_fingerprint 语义，escalate 结论同样计入防抖指纹）

- **[arbiter:expand-h] 升级闸门冻结落地与修复链在飞 run 缺互斥协调（承接/分流互斥滞后）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：bug-found 修复链已受理派发时，升级闸门按 fail_rounds 机械冻结不重检「修复在飞」态，误杀在飞修复 run：浪费 impl 预算（本例 budget_used 已 3）并丢弃可能已完成的修复进度；同型场景每次「第 3 轮失败恰逢修复链在飞」都会复现。
  - 证据：.fenix/STATE.md _impl_diagnosis={terminal:error,attribution:'spec frozen',tasks_checked:23}+updated=05:27:00Z；run 归档 impl-expand-help-docs-coverage-ux-1796274806-a1 于 05:13:26Z 启动；code-fix-fastlane 04:58:25Z 受理修复并派发；升级闸门 fail_rounds=3 在 round3 判定后延迟至 05:13-05:27 间落地冻结，终止在飞修复 impl run。两源互证：STATE 终止归因字段与 run 归档/分支零提交对账。；触发 run_id=arbiter-expand-help-docs-coverage-ux-1796276209（签名 expand-help-docs-coverage-ux::verify_fail_escalation，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 verify_fail_escalation（spec=expand-help-docs-coverage-ux）：'expand-help-docs-coverage-ux' 升级闸门连续失败第 3 轮，已冻结等待人工裁决。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：升级闸门冻结落地前重检该 spec 是否有在飞 impl/code-fix 修复 run（在飞则顺延一个扫描周期再判）；或 judge 受理修复申报（_repair_dispatch_fingerprint 登记后）至修复 run 终态期间挂起升级闸门计数。

- **[arbiter:expand-h] 修复申报受理指纹门新鲜侧可取自不含修复的盘面轮次**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：受理门的「指纹已变化=进展」判据对失败面漂移产生假阳性受理：修复未被任何含修复的构建验证即被判进展，与升级闸门的「仍在失败」结论同秒并存，受理语义失真并放大无效重派。
  - 证据：fenix-harness.log 2026-12-03T05:26:59Z 同秒两条互斥结论：「修复申报受理放行（fastlane 子集重验指纹已变化 8dc8a9fd9ca0≠派单 73556135dd51，判进展）」与「升级闸门连续失败第 3 轮→冻结」；STATE _judge_repair_last_fresh_fp=8dc8a9fd9ca0 源自该子集重验轮，而该轮执行根为未含修复的 main 树——指纹变化实为滚动失败面非确定性漂移（对照：早期 warning 期同实例复验 34ms MATCHED，judge 第5轮同代码确定性 y=25825）。能力页 judge-repair-claim-gate 已防「缓存作新鲜侧」，未防「新鲜轮不含修复」。；触发 run_id=arbiter-expand-help-docs-coverage-ux-1796275619（签名 expand-help-docs-coverage-ux::verify_repeat_failure，来源 chain-handoff:verify-repeat-failure）
  - 调查评估：触发信号 verify_repeat_failure（spec=expand-help-docs-coverage-ux）：'expand-help-docs-coverage-ux' 连续 3 轮同失败签名（早期介入路由），Arbiter 早期调查介入。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：受理点取盘面新鲜轮指纹前对账该轮执行根是否可能包含修复（分支合回状态/build_fingerprint 对账）；不可能包含时降级为「缺有效新鲜侧」按拒收/重派处理，不判进展；或在受理放行与升级计数之间加一致性仲裁（同轮不得同时产出「进展」与「同签名失败」两种记账）。

- **[arbiter:expand-h] fastlane 纯 web 场景集子集重验前缺修复合回 main 步骤**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：接受 · 删除：是
  - 影响：fastlane 轻量修复路线对纯 web 场景集（执行根=main 树）结构性失效：修复永远无法被框架自己的受理重验看到，子集重验必败→回落整轮→叠加升级闸门可把已修复的 spec 冻结误杀（本次实毁：并行 impl 修复 run 被终止、spec 冻结、两个下游 spec 级联阻塞、judge 重跑预算烧至上限）。受影响面=所有走 fastlane 承接且失败场景含 web 类的 spec。
  - 证据：.fenix/logs/fenix-harness.log 2026-12-03T05:26:05Z-05:26:59Z：code-fix-fastlane run 成功后直接进入「[阶段2] fastlane 子集重验」，日志明示「执行根: main-tree（纯 web/api 集或快照不适用，不隔离）」；修复实际落在分支 fenix/expand-help-docs-coverage-ux-1796273905（fix-out-expand-help-docs-coverage-ux.jsonl status=fixed），全窗无任何 merge/合回动作行；core/pm_engine/verification/fastlane.py 的 subset_reverify→_execute_stage2 全链无合回步骤；结果：子集重验对不含修复的 main 必然复败（toc 约 6 秒再败），回落整轮并回写上一轮全量报告（report.json 内容时间戳 04:53:15、mtime 05:26:59）。；触发 run_id=arbiter-expand-help-docs-coverage-ux-1796275619（签名 expand-help-docs-coverage-ux::verify_repeat_failure，来源 chain-handoff:verify-repeat-failure）
  - 调查评估：触发信号 verify_repeat_failure（spec=expand-help-docs-coverage-ux）：'expand-help-docs-coverage-ux' 连续 3 轮同失败签名（早期介入路由），Arbiter 早期调查介入。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：三选一或组合：①子集重验前若修复分支存在且台账 status=fixed，先经框架合回门（merge gate）将修复合回 main 再执行子集重验（合回即受理前置条件）；②纯 web 集子集重验执行根改指向修复分支的构建实例（复用 verify-serving 隔离通道），通过后再合回；③子集重验败时先对账「修复分支合回状态 vs 执行根可见性」再计入失败轮次/升级——合回缺失时不得计入升级闸门连败计数，改记「受理重验空转」诊断信号。

- **告警台账未处理积压实测95条，上窗成批清账6条但存量结构曝光**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：admin_alerts 台账（告警台账）当前未处理告警实测 95 条，较上窗条目点名的「约 18 条」大幅扩容——扩容主因是三类此前未入清单的存量首次整体曝光：蒸馏欠账催办 13 条自 11-21 起每拍积压从未清账、untracked 散件 info 提示约 33 条（含本窗 12-02T03:27 同秒批量 29 条，见可改进#3）、Administrator 处置中标记约 15 条（多为 run 已终态后滞留的处置中标记）。上窗人工清账动作首次成批（清了 6 条）但仍远慢于产生节奏，超期提醒循环空转持续。
  - 证据：admin_alerts.json 实测未处理（handled=False）95 条，构成抽样核对：knowledge-distill 欠账催办 13 条（cfe4d03e869a 11-21 起 至 357c4573f4db 12-02T16:04Z 每日一拍全部积压）；untracked 首现/滞留 info 约 33 条（12-02T03:27:54-57 同秒 29 条 d91612b3dd9e 等，另有 11-24 至 11-30 零星 4 条）；处置中标记（Administrator 处置中 disposition）约 15 条（f65493462940 11-20 至 e348d75f50f0 12-01，多数对应 run 已终态）；daemon_errors 误报 critical 3 条（e023cd996ad7、6eeaf39fdf9f、9c7e6a0a2ee4）；散件 WIP 升级链约 8 条；车道预算 info 6 条。清账对照：上窗点名的幻影 2 条（ed8a896db812、f5f1e198e70e）12-02T02:16:43 同秒清账，归档 spec 冻结 2 条（60b032af99b0、b1b142eb677a）与车道预算 2 条（a61ce1ab10e6、5ddc00ab227a）已不在台账（清账或裁剪出清）。
  - 调查评估：合并重述 2026-12-02#可改进#5、2026-12-01#可改进#3（部分好转+规模曝光）。已核实事实：95 条总量与分类构成、6 条清账对照逐一度核；上窗条目口径（约 18 条）只覆盖了部分类别，本窗按台账全量实测补全——蒸馏催办 13 条与处置中标记 15 条是首次完整入账的积压面。根因分层：多数条目底层问题已解或已翻页（主树干净、402 已过、复核已救回、预算窗口已翻页），纯剩告警生命周期尾账；联动闭合机制种子（bff2ae6556ae 归档撤销终态联动、c1a2beb174b7 失效升级收口）滞留 pending 队列（见可改进#6）；「Administrator 处置中」标记在 run 终态后不自动收口是新曝光的子形态（本窗 e348d75f50f0 即 Administrator run 秒死于 402 后标记滞留）。与存量关系：人工清账从「未成惯例」演进为「已开始（单批 6 条）但节奏慢于老化」，方向正确、量级不足。结论：一次批量清账+放行两个机制种子即可大头出清，95 条规模本身证明逐条人工清账不可持续。
  - 建议：①人工按类别批量清账（底层问题均已解或已翻页，清账注记指向对应提交/救回 run）：蒸馏催办 13 条可仅清最新一拍其余随归档动作消解、处置中标记按对应 run 终态核对后清、daemon_errors 3 条与车道预算 6 条直接清；②随自进化接受批次放行 bff2ae6556ae 与 c1a2beb174b7 两个机制种子；③对「处置中标记」增加 run 终态联动收口（run 已有终态即自动 resolve 标记并留痕）。

- **untracked盘点单轮输出约9.7万构建产物路径，29条首现info同秒批量后复位**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：主树 untracked 散件盘点（worktree-vc 周期盘点，将主树未跟踪文件归因归组的只读探测）12-02T03:27:54-57Z 单轮把约 9.7 万个已被 .gitignore 覆盖的构建产物文件当 untracked 输出，一次性落账 29 条首现 info 告警与约 54KB 带全量文件清单的日志；13:29Z 注册表重写后全部复位，当日未再复现，当前 porcelain 视角仅 3 个真实散件。复发敞口=单轮批量为告警面与日志面制造一次约 30 条级冲击，且越阈集合的内容级指纹（逐文件 sha256，主树锁内）在存续期内每轮盘点都付全量读盘成本。
  - 证据：29 条告警（d91612b3dd9e 至 49fe70c8a2f1）created 集中在 12-02T03:27:54.059-57.926Z 同一秒级窗口，文案均为「目录型产物集合首现提示」，涉及 .debug/.local/.playwright-cli（2113 entry）/.superpowers/MagicMock（4031 entry）/各层 __pycache__/dist/dsh-bundle/node_modules（89938 entry）等构建产物目录；对应日志 32 行合计约 54KB（每条携带全量文件清单，单条最长数千项）。真伪实测：这些目录当前仍在磁盘（MagicMock 4056 文件、.playwright-cli 2113、tests/__pycache__ 654），git check-ignore 逐路径匹配现有规则（.gitignore:2 __pycache__/、:29 .playwright-cli/、:89 MagicMock/、:101 node_modules/），git status --porcelain 当前仅 3 行（docs/plans 两件与 _inbox 一件，用户侧产物）；.gitignore 近期零改动（git log --since=2026-11-28 为空，MagicMock 规则 11-10 提交 0e620cdf3 入库）；注册表 .fenix/stray_untracked_registry.json 13:29Z 重写后 first_sight_dirs 已空。盘点器源码 core/worktree_manager/stray_wip.py 的 entries 源为 git status --porcelain -uall 流。
  - 调查评估：在 worktree-vc 主树 WIP 盘点车道暴露，本窗新形态（既往 untracked 提示均为零星真实散件）。已核实事实：29 条告警同秒批量、目录现存与 ignore 匹配、.gitignore 历史清白、注册表复位时刻逐一度核。根因未定、多假说并存：该轮 porcelain 输出了这些目录说明当时 ignore 规则未在 git 视角生效——假说 a：该轮 git 命令执行环境异常（cwd 错位/excludesFile 覆盖等，00:16:30Z daemon 刚经陈旧自愈重启装载台账修复批新代码）；假说 b：重启装载的 stray_wip.py 当批两个提交（1c9f06db9、237cf7da2）在 untracked 收集路径引入回归——但若是稳定 bug 应每轮复现而当日仅此一轮；假说 c：并行 git 操作的瞬态 index 状态。三假说证据均不足，不预设。文案中的「gitignore 草案」是归组器机械生成的建议文本，不能作为规则当时缺失的证据。与存量关系：untracked 首现提示机制本体（evo-stray-first-sight-prevention）按「同目录仅提示一次、目录消失复位」设计工作，本次 29 条恰是复位逻辑对一次性异常输出的正常消费；此前 11-05 窗的「逐分钟全量刷日志」聚合改造针对持续重刷，本窗是一次性批量冲击，形态不同不重复立项。结论：单窗零星事件+根因未定，先取证再定是否立项；实害为告警面 29 条噪音与 54KB 日志，若 03:27-13:29 复位前每轮盘点对越阈集合做内容级哈希则另有锁内读盘成本（轮次未核实，不量化）。
  - 建议：①取证优先：在盘点器对 porcelain 输出加一条防回归预检（单轮 untracked 路径数超阈值如 1 万即记 WARNING 并抽样核对 check-ignore，命中即为环境/代码回归取证留痕），同时对首现提示的单轮落账条数设上限（如单轮至多 5 条、余量聚合计数一行），避免同类批量冲击告警面；②29 条存量告警随可改进#2 的批量清账一并处理（构建产物目录均已消失复位、无需处置）。

- **幻影成功2条自查告警已清账，收尾分类缺口第十二窗未修**
  - 自进化：问题不成立 / 建议不合理 / — 不需要
  - 影响：死于 API 错误的 run 被收尾链按 result 行存在记成 success 的分类缺口（幻影成功）连续第十二窗未修；但挂账 4 天的 2 条自省升级告警已由人工清账（上窗条目的告警空转半边已解），本窗 11 个失败 run 全部带 error 行被正确记账（失败统计 11 与档案逐一吻合、零失真），零新例零告警。修复缺位下每次 429 收尾期复发仍会污染成功统计（429 死亡带 result 行的形态，11-13 窗 3 例、11-27 窗 2 例实锤）。
  - 证据：告警 ed8a896db812 与 f5f1e198e70e（self_review_phantom_failure，自省分类疑幻影失败信号，指向 11-27 窗两个 fast-track 秒挂 impl run）实测 handled=True、handled_at 均为 2026-12-02T02:16:43Z（同秒成批清账，与归档冻结 2 条、车道预算 2 条同批）；本窗 11 个失败 run 终态全部 terminal=error 进入失败统计（与档案逐一核对吻合）；上窗代码级结论（core/agent_runner/runner.py 的 synthetic 判别仅覆盖「Request timed out」单轮超时通道，无「exit_code≠0 且尾部 assistant 为 <synthetic> 改记 failed」收尾分类）本窗窗口内无相关代码改动。
  - 调查评估：重述 2026-12-02#可改进#2（部分好转：告警面已清、缺口未修）。已核实事实：两告警清账时刻、本窗失败记账正确性（11/11 档案核对）、代码零改动逐一度核。根因同前十窗：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 synthetic 标记——本窗 402 死亡恰好都带 error 行所以被正确归类，记账正确性依赖死亡形态而非防线。与存量关系：该修复在既往自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码；告警面清账说明人工通道活跃，但代码修复不在其中。结论：确定性可修的小改，告警清账不消除缺口本身，429 复发时仍会重现污染+新告警（比照先例清账即可，代价可控）。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed 或 partial」小改，使失败统计不依赖自查信号兜底；落地前若再现 429 死亡 run，按 12-02 清账先例及时销账新建的自查告警。

- **audit仲裁欠账持续，17条escalated零消费仲裁文件仍未创建**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）的 17 条待人工仲裁疑点零消费持续，仲裁登记文件 .fenix/knowledge_audit_arbitration.json 再次实测不存在，知识矛盾悬置的欠账本体不因提醒降频消解；降频改造生效后提醒噪音已止（窗内零 audit 聚合提交），但消费通道零进展。
  - 证据：仲裁文件 ls 实测不存在（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费的文件）；窗内 git log 零 audit 聚合提醒提交（每周一拍节拍下本窗无拍）；todo.md 2026-11-02 节现文案「17 条待人工仲裁……（已降频为每周一拍、欠账仍在）」（上窗在档口径，本窗零变化）；体检误报判据修复种子 b4345461f7ab（knowledge-anchor-inline-shorthand-resolution）滞留 pending 队列（与可改进#6 同源）。
  - 调查评估：重述 2026-12-02#可改进#6、2026-12-01#可改进#4（持续：连续多窗零进展）。已核实事实：仲裁文件不存在、窗内零提醒提交、种子滞留状态逐一度核。根因同前：仲裁只能由人工按指纹登记（框架仅负责聚合提醒与龄期计数），用户侧持续未执行，属人工闭环缺失非框架缺陷；降频改造已落地使提交噪音止住，欠账本体不因降频消解。与存量关系：体检与提醒机制按设计工作；UpdatePanel.tsx 真悬空锚点（auto-update.md 指向已搬迁路径）按上窗实测改一行即销账，仍未动。结论：双线（仲裁登记+锚点修正）零进展，人工一次登记+一处修正即可大头出清。
  - 建议：①人工一次性按 .fenix/knowledge_audit_findings.json 的 17 条 escalated 指纹在仲裁文件登记决定，框架自动消费后提醒即停；②把 auto-update.md 第 33 行 UpdatePanel.tsx 锚点改为 settings/components/ 路径销账；③随接受批次放行 b4345461f7ab 修体检误报判据。

- **输出纪律观察窗第四窗：续审形态与code-fix均低位，全仓形态挂起未复验**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗零命中：夜审因主 run 死于 402，唯一完整夜审样本是 writeoff 锚续审形态（剩余 147 文件），占比 5.6% 低位但与全仓审查形态（上窗反弹至 49.2%）不可直接对照——上窗设定的「全仓占比 ≥45% 即转模型对照」处置条件本窗无样本可验，观察挂起一窗；code-fix 车道 5 个 run 占比 8.8%-34.0% 全部低于线，正面信号维持。
  - 证据：续审 run code-review-1796154304 终态 run_metrics turns=681/text_turns=38（5.6%）、model=glm-5.3-flash，manifest 实测 redispatch_of=code-review-1796151001、reason=writeoff_resume、files 147 个（writeoff 锚扣除被杀 run 已完成部分，非全仓 387 文件形态）；code-fix 五 run 终态行逐一度核：1796151736 87/290（30.0%）、1796153064 50/345（14.5%）、1796157459 127/373（34.0%）、1796160722 54/519（10.4%）、1796166297 39/444（8.8%），均未过双条件线。
  - 调查评估：观察条目（2026-11-30#可改进#5、2026-12-01#可改进#6、2026-12-02#可改进#1）第四窗回访，观察挂起。已核实事实：全部样本占比与 model 字段按档案双源核对一致；1796154304 的 manifest 字段证实其为限流终局续跑形态（writeoff 锚续审）而非全仓审查——占比与轮数结构性低于全仓形态（上窗全仓 2309 轮 49.2% vs 本窗续审 681 轮 5.6%），不可作为纪律节生效或失效的证据。与存量关系：evo-add-review-lane-text-turn-convergence 已归档入库；止损判据（连续 3 轮占比无压降转模型对照）对 code-review 全仓形态的计数本窗不推进也不归零（无样本），code-fix 半边持续低位。结论：本窗如实记录观察挂起，处置条件留待下窗全仓样本复验；本条为观察留痕，零代码动作。
  - 建议：下窗夜审若恢复全仓形态且占比 ≥45%，按止损判据对 code-review 车道转模型版本对照处置（按 run_metrics 的 model 字段出对照报告），不在提示词层继续迭代；code-fix 半边维持观察。

## 2026-12-04

### 知识真相源
- audit 待人工发现：spec/knowledge/domains/ui-prototyping/uidebug-annotation-loop.md：锚点悬空: GET/POST/DELETE；锚点悬空: focusin/focusout；锚点悬空: bubble/capture/early/delayed；锚点悬空: Playwright/Chromium
- audit 语义项转写失败：contradiction（spec/knowledge/domains/ui-prototyping/prototype-annotation-loop.md × spec/knowledge/domains/ui-prototyping/uidebug-annotation-loop.md），请人工核查
- audit 语义项转写失败：contradiction（spec/knowledge/domains/self-evolution/architect-agent.md × spec/knowledge/domains/spec-lifecycle/start-after-scope-config.md），请人工核查
- audit 语义项转写失败：contradiction（spec/knowledge/domains/provider-models/llm-health-check.md × spec/knowledge/domains/ui-prototyping/uidebug-annotation-loop.md），请人工核查
- audit 语义项转写失败：contradiction（spec/knowledge/domains/code-review-lane/impl-code-review-tuning.md × spec/knowledge/domains/dispatch-scheduling/dispatch-concurrency-tuning.md），请人工核查
- audit 语义项转写失败：contradiction（spec/knowledge/domains/code-fix-lane/code-fix-config.md × spec/knowledge/domains/dispatch-scheduling/dispatch-concurrency-tuning.md），请人工核查
- audit 语义项转写失败：contradiction（spec/knowledge/domains/code-fix-lane/code-fix-config.md × spec/knowledge/domains/code-review-lane/impl-code-review-tuning.md），请人工核查
- audit 语义项转写失败：contradiction（spec/knowledge/domains/code-fix-lane/code-fix-config.md × spec/knowledge/domains/code-fix-lane/code-fix-config.md），请人工核查
- [x] knowledge-distill 重试：归档 docs-impact-declaration — run 失败: claude 进程非零退出（exit=1）；stderr 尾部: Claude Code doesn't recognize the model "glm-5.3-flash", so it assumes a context window of 1m tokens. Update Claude Code, or see https://code.claude.com/docs/en/model-config#correct-the-window-for-a-gateway-or-custom-model-id to set the window. [claude-code:unrecognized_model] {"model":"glm-5.3-flash","query_source":"sdk"}；拒识形态 unrecognized_model（生效模型名 glm-5.3-flash，显式传名仍被拒属确定性失败），不重试

## 2026-12-05

### 知识真相源
- audit 待人工发现：spec/knowledge/domains/workstation-integration/playgroup-panel.md：锚点悬空: 200/SSRF

- audit 待人工发现：spec/knowledge/domains/workstation-integration/integration-verify-timeline.md：锚点悬空: time/kind/round/endpoint/trigger/elapsed/progress/status/phase/current_scenario；锚点悬空: rounds/trigger/stop

- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/dashboard-frontend-load-budget.md：锚点悬空: web/cli

- audit 待人工发现：spec/knowledge/domains/admin-ops/ops-alert-badge.md：锚点悬空: alerts/count

### 可改进
- **[arbiter:evo-add-] env阻塞回执校验竞态归因盲区（复位被fast-track重入逆转误判处置无效）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：env 阻塞族处置闭环的自动接续重验在「复位成功但被竞态逆转」形态下必产假阴性回执告警：处置者被误记无效语义、烧一次 arbiter 调查配额（本次约 $2）、升级链重复挂包（前一 arbiter 已因同根问题挂包一次）；同形态每复发一轮即重演
  - 证据：fenix-harness.log 03:23:18.592 处置复位迁移 blocked→testing 落地后 190ms 内经 spec_implemented→fast-track 恢复重入→洗白门禁拦截→机器冻结写点逆转回 blocked+frozen（行 8494–8502 毫秒级连续序列）；回执校验器以 10 分钟稳态窗判「既无迁移亦无派发」落告警 b098e7981576；与已入库 todo 7b80b10a9（fast-track 重入消费陈旧报告）、fbac86eb8（冻结点绕过 freeze_for_human）为同根三联缺口，本次为三联之第三面（校验器侧）；触发 run_id=arbiter-evo-add-adjudication-choice-coverage-and-stale-nudge-1796444392（签名 evo-add-adjudication-choice-coverage-and-stale-nudge::env_fix_receipt_unverified，来源 startup）
  - 调查评估：触发信号 env_fix_receipt_unverified（spec=evo-add-adjudication-choice-coverage-and-stale-nudge）：处置回执落地校验失败：处置（run=admin-evo-add-adjudication-choice-coverage-and-stale-nudge-1796440615-1，signal=manual-intervention，source=disposition-auto-reset）声称已修复并复位重验（预期终态 testing），但判定窗 10.0 分钟内既无 STATE 迁移亦无预期类型 run 派发——处置标记无效，不记成功语义。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：方案一：回执校验窗内若观察到 testing 段迁移（含 spec_implemented 事件）后紧跟机器冻结写点的逆转迁移对，改判「复位被竞态逆转」为 gap 归因而非「处置标记无效」，免烧 arbiter；方案二（源头消除）：处置复位落地后对 fast-track 恢复重入通道加互斥让位（复位后冷却窗内禁止重入收尾推进），使 testing 稳态存活至 verifier 自然入队

- **[arbiter:evo-add-] fast-track恢复重入无条件消费陈旧验证报告致env阻塞伪影累积**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：restart_request 高发窗口内已修复 spec 的重验被伪影阻塞计数反复升级，每轮烧一条 admin run 配额与成本；verified 洗白门禁兜底正确但治标不治本——同类竞态在第 2 轮直接把 spec 推入冻结转人工，自动化链路对「报告新鲜度」零防御
  - 证据：.fenix/logs/fenix-harness.log 两个窗口同型：03:16:52-55（daemon 重启恢复链 re-triggering verify→fast-track 恢复重入消费 02:57 陈旧 report.json→洗白门禁拦截→env 阻塞第 1 轮）与 03:23:18.621-.640（复位直通道 blocked→testing→spec_implemented 事件→fast-track 恢复重入 13ms 后再次拦截同一报告→第 2 轮→冻结）；report.json mtime 02:57:36 早于修复 commit 55989d186（03:11 落库），修复后无任何新验证轮；两个 admin run（1796440615/-1）处置记录独立上报同一观察；52 分钟内烧 3 条 admin run+1 条 Arbiter run；触发 run_id=arbiter-evo-add-adjudication-choice-coverage-and-stale-nudge-1796440999（签名 evo-add-adjudication-choice-coverage-and-stale-nudge::verify_env_blocked，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 verify_env_blocked（spec=evo-add-adjudication-choice-coverage-and-stale-nudge）：用户指令冻结：验证环境阻塞连续 2 轮，admin 处置未奏效，转人工 — 0/9 场景通过（全部失败）不得判 verified
  > [成本参考] 重新出题成本：累计 $16.93 / 27.1M tokens。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：fast-track 恢复重入收尾推进前校验报告新鲜度：report 生成时刻早于该 spec 场景集指纹最近变更时刻（或 verify-progress 最近写点/修复 commit 时刻）即不消费、改派 verifier 实跑重验；辅助：恢复重入前比对报告轮次与 STATE 验证记账字段一致性（_verify_infra_rounds/_verify_redo_count），不一致按陈旧报告拒消费

## 2026-12-07

### 浪费
- **维护窗口两次外部停机连杀在飞code-fix批worker，约38分钟run作废**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：12-06 凌晨维护窗口内两次停机各 SIGTERM 杀死一个在飞的 code-review 台账修复 run，合计约 2266 秒（37.8 分钟）run 时长作废并重派；交付零损失（分支与 preservation ref 保全、修复提交继续落库），实损为两个报废 attempt 与重派成本，并暴露外部停机路径零排水的守卫残余缺口。
  - 证据：日志 18:34:40Z「code-fix 批在飞，自愈跳过（不杀批 worker/回归）」声明后 7.4 秒即 Shutting down、2 秒后 SIGTERM 杀 code-fix-1796494989（code-fix 台账修复 run，duration 701.2s、165 轮）；20:44:30Z 同型声明后 4.1 秒 Shutting down、SIGTERM 杀 code-fix-1796501912（同车道 run，turns=246、duration 1565.1s、停滞 396 秒）；两档案尾部均为 interrupted(reason=daemon shutdown)+error「Exit code: 143」（143 成批=排水屠杀签名），cleanup_orphans（停机后孤儿 worktree 清扫）保护集 0 项、仅 preservation ref（保全引用锚）挂分支；重启后警告「agents.run_drain_max_seconds 申报 300，admin.shutdown_drain_seconds 0」；三次停机（18:34/20:17/20:44Z）均无「陈旧自愈触发」与「Drain: planned restart」行，对照同窗四次正规自愈重启（22:12/03:01/03:57/04:28Z）drain window 300.0s 全部生效且零在飞被杀。
  - 调查评估：在 code-review 台账修复密集批（窗口内约 60 个台账修复/merge 提交）收尾期暴露。已核实事实：两次杀 run 的守卫声明与实际行为矛盾（声明跳过后数秒内仍停机）、排水窗被绕过（无 Drain 行、SIGTERM 距 Shutting down 仅 2-4 秒）、保护集为空、对照组四次正规自愈排水 300s 全部生效，均逐行核实。根因分层：直接诱因指向人工维护窗口——收件箱知识页 spec/knowledge/_inbox/pending/integration-verify-container-ops.md 自述「data-root 已迁 NVMe（2026-12-06）」流程含 systemctl stop docker，迁移操作时窗与三次停机吻合；且 13:01:13Z 一次重启后的新进程 PATH 混入 .vscode-server 路径并致 harness 可执行文件 claude 不可达 93 分钟（告警 625cf1dee2b6，lane_env_unavailable 环境不可用信号，arbiter/repair 车道前置自检拦截派发，14:35:27Z 探针转 healthy 自动关闭，期间零 arbiter 派发需求故零实损）——人工从会话环境执行重启的旁证强、无直接操作日志，触发源未逐项核实不预设。系统性缺口在外部停机路径：planned restart 的 300 秒排水窗（evo-add-drain-inflight-run-protection 交付）与「批在飞自愈跳过」守卫只约束自愈链自身，外部 systemctl 停机走 admin.shutdown_drain_seconds=0 零排水、绕过守卫、无 WIP checkpoint。与存量关系：2026-11-04 窗「重启杀在飞 run」条目建议的排水窗 ≥300s 已对自愈/planned restart 路径落地并经本窗四次零损失验证；外部停机是其未覆盖半边，属该家族首次人工维护形态实证。结论：一次性诱因+守卫面残余缺口，代价可控，敞口=每次人工停机撞上批在飞即再现。
  - 建议：①把 admin.shutdown_drain_seconds 同调至 300（重启警告已自述此调法），使外部停机同样享受排水窗与批在飞等待；②迁移/维护类 runbook 增补「停机前检查批在飞」步骤；③cleanup_orphans 对停机杀死的批 worker worktree 复用 drain-preserve 落 WIP checkpoint，替代仅 preservation ref 锚引用。

- **API停滞22窗回落至57.6分钟，新落账的单run越线告警7条全部无人消费**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：窗口内 9 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）3457.3 秒约 57.6 分钟纯墙钟等待，为廿二窗序列（…126.7→23.0→101.6→57.6）的回落窗，零失败零金额损失；新事实是单 run 停滞累计越线告警面首次真实落账 7 条 warning 且全部 handled=False，若持续无人消费将复刻告警尾账积压模式（12-03 窗该台账未处理量曾实测 95 条）。
  - 证据：车道级日汇总四行相加 130.1+998.4+1567.7+761.1=3457.3 秒；夜审 code-review-1796486672（夜间全仓代码审查 run）stalls=20、合计 1567.7s、墙钟 8296s 占 18.9%——26.1 分钟逼近 30 分钟车道预算线未破，零预算告警与摘要口径一致；7 条「单 run API 停滞累计越线」告警（如 9c399888c4ba 指向 code-fix-1796501912 停滞 396s 占墙钟 25.3%）2026-12-06T14:36:21Z 同秒批量落账、全部 handled=False；窗口内 provider 换道零出现（全日志末条 provider switched 停在 12-05T02:03Z）。
  - 调查评估：在夜审与 code-fix 台账修复批两车道暴露。已核实事实：合计按车道日汇总相加重算、越线告警原文与台账 handled 状态逐一度核；出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 101.6 回落本窗 57.6，条件不成立。与存量关系：检测/记账/车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作；单 run 累计越线告警面（承接件 evo-add-run-stall-budget-warning 滞留活跃区）本窗首次产生真实信号——但其消费出口未定义（warning 级留痕、无自动过期、无聚合出口），与历史 info 级车道预算告警积压 6 窗才人工清账的先例同构。结论：走势留痕零代码动作，唯一可行动面是给新告警面定义常规出口。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；为单 run 越线 warning 定义常规出口（同类告警随 run 归档自动过期、或按日聚合为单条），避免复刻尾账积压；存量 7 条随出口落地一并出清。

### 失误
- （当日无）

### 可改进
- **env阻塞三联缺口修复过半：冻结面已修闭环，恢复重入新鲜度与回执竞态归因两面仍开放（持续）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：12-05 窗 arbiter 挂账的 env 阻塞同根缺口中，冻结写点与冻结文案两面已修闭环，但 fast-track 恢复重入消费陈旧验证报告（伪影阻塞累积）与回执校验竞态归因盲区两面连续第二窗未修；复发敞口为每次 restart 高发窗内的 env 阻塞伪影重演——首次实测 52 分钟烧 3 条 admin run 加 1 条 arbiter run。
  - 证据：已修实锤：core/pm_engine/verification/escalation.py:982-988 冻结态改走 freeze_for_human（机器「冻结+告警」成对单一入口）并写 _frozen_source/_frozen_signal_type 结构化标记，925-936 行注释明示「机器冻结不携带 FREEZE_ERROR_PREFIX……fbac86eb8 todo 闭环」；承接 spec evo-add-adjudication-choice-coverage-and-stale-nudge 已实现合回（merge c47ea29ac）且知识已蒸馏（提交 60b098866）。未修实锤：core/pm_engine/verification/fastlane.py 全文无「报告新鲜度校验」逻辑（1459-1485 仍为既有受理指纹门），core/admin_monitor.py:1734 env_fix_receipt_landed（env 修复回执落地校验器）判据仅放宽为「STATE 迁移或预期类型 run 在场任一」，无「复位被 fast-track 重入逆转」的竞态归因改判。
  - 调查评估：在 evo-add-adjudication-choice-coverage-and-stale-nudge（env 阻塞处置链）暴露，重述 2026-12-05#可改进#1 与 #2（持续，本窗零复发属窗内无 env 阻塞事件、非防线生效）。已核实事实：两面已修（代码+merge+蒸馏三源互证，判 resolved 见 resolved 数组）与两面未修（源码逐段读出）如上。根因同前窗结论：fast-track 恢复重入通道对「report 生成时刻早于修复 commit 时刻」零防御；回执校验器对「testing 迁移后紧跟机器冻结逆转」的迁移对不做竞态归因。与存量关系：#1/#2 不在该 spec 交付面（tasks 只覆盖注册表扩桶/超时催办/测试/存量消化），spec/changes/ 53 个活跃件无承接。结论：两面确定性可修、建议方向未变。
  - 建议：①fast-track 恢复重入收尾推进前校验报告新鲜度（report mtime 早于该 spec 最近修复 commit 即拒消费、改派 verifier 实跑重验）；②回执校验窗内观察到「testing 段迁移后紧跟机器冻结写点的逆转迁移对」时改判「复位被竞态逆转」而非「处置标记无效」；两面可随 env 阻塞处置链下次交付顺带落地。

- **蒸馏欠账docs-impact-declaration第3天major催办：终局出口两通道均落地但该行两不沾**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：docs-impact-declaration（帮助文档影响声明 spec）的知识蒸馏（归档件提炼知识页的车道）自 12-04 失败后欠账第 3 天，窗末催办告警升级 major 且 handled=False，知识页持续缺位；终局出口机制已实现合回且旧账行已被龄期挂起，但本行落入「cause 在瞬态词表却无批次可改判、龄期未满 14 天不可挂起」的缝隙，催办将按 24 小时节拍再空转约 11 天。
  - 证据：告警 8005d4376a32（knowledge_distill_retry_stale 蒸馏重试欠账催办信号，2026-12-06T16:02:02Z，major，「docs-impact-declaration（登记 2026-12-04，欠账 3 天）升级为 major」）handled=False；.fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-12-07；终局出口实现 core/knowledge.py:1989 TRANSIENT_MISATTRIBUTION_CAUSES={"unrecognized_model"}（该行失败 cause 恰在词表）、:1993 RETRY_SUSPEND_AFTER=14 天；.fenix/knowledge-distill-pending.json 实测 batches=[]（无待蒸馏批次，改判后无重试路径）；对照 todo.md 457 行旧账（登记 11-17 已满 14 天）带 suspended=2026-12-06 注记——挂起通道已真实工作。
  - 调查评估：在蒸馏车道消费面暴露，重述 2026-12-04#知识真相源#9（持续，欠账第 3 天）。已核实事实：催办告警、状态文件、词表与封顶常量、pending 台账空、旧账挂起注记逐一度核。根因：终局出口（evo-distill-retry-ledger-terminal-exit，merge af6113ac4、tasks 全勾、知识已蒸馏 38aef78b2）按设计工作——挂起需登记日起 14 天（12-18 才到）、改判需可重试路径（pending 台账空）——但「12-04 unrecognized_model 拒识已被 11-17/11-18 窗同日 8 连成功证伪为瞬态」的既有结论不会自动应用到尚不满封顶的 active 行，机制闭环与事实修复之间留有空转窗。与存量关系：闭环（auto-close）+终局出口两层均已入库，本窗缝隙在其设计留白处非缺陷。结论：人工一次动作即可消解，机制面可留一枚小改进。
  - 建议：①人工登记一次 docs-impact-declaration 补蒸馏批次（归档件知识页随即补齐、催办止住，登记 pending 批次同时解锁改判通道）；②机制小改：cause 在瞬态词表且登记日后同车道有成功蒸馏证据（_distill_result_dates 扫描已存在）的 active 行允许提前转 suspended 或直接重试一次，不等 14 天封顶。

- **audit待人工52条语义疑点与13条锚点悬空行恒定，简写回退落地后剩余形态逐轮仍报（持续）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：知识体检（knowledge audit，知识真相源周期巡检）的人工消费面持续积压：52 条语义疑点（contradiction 50 条加 duplicate 2 条）零仲裁，人工仲裁登记文件至今不存在；锚点悬空类本窗末体检仍新登记 1 条（adjudication-choices-registry 的 env/verify 斜杠简写被当路径锚点），此前登记的锚点行（12-04 节 uidebug-annotation-loop 的 GET/POST/DELETE、12-05 节四页）也原样在档——简写引用回退（evo-knowledge-anchor-inline-shorthand-resolution）只消化了部分形态，复发敞口为每轮体检对未覆盖形态重复登记、人工欠账零收敛。
  - 证据：findings 台账 .fenix/knowledge_audit_findings.json 实测 52 条语义项（escalated 27、suspected 5、exempt 20），12-04 新报的 7 条 contradiction（知识页互相矛盾）first_seen=2026-12-04 全部 escalated 在档；仲裁文件 .fenix/knowledge_audit_arbitration.json 实测不存在；todo.md 12-04/12-05/12-06 三节锚点悬空行全部在档（12-06 节 env/verify 系本窗末体检 2026-12-06T16:02Z 新登记）；体检日志「修 0 / 转写 0 / 待人工 52」12-05 与 12-06 两轮完全一致。
  - 调查评估：重述 2026-12-04#知识真相源#1-8、2026-12-05#知识真相源#1-4、2026-12-06#知识真相源#1（持续）。已核实事实如上；本轮特别更正一个易误判点：体检登记实现（core/knowledge_audit.py:606-610）是「发现集变化整行替换、页内发现清零整行摘除」的 upsert 语义——登记行仍在 todo 等价于本轮体检仍发现该悬空，不能以「不再新增行」推断已修复；据此本窗对历史锚点条目全部不判闭环（行在档即未修复），shorthand-resolution 判据（merge 99e1c9e80、蒸馏 94f2a3186 于 12-05 落地）未覆盖 GET/POST/DELETE、200/SSRF、web/cli、env/verify 等斜杠组合形态。根因同前窗：语义矛盾仲裁与锚点修正只能人工执行，每周一拍降频提醒已生效但欠账本体不动。结论：人工欠账为主、判据补全为辅。
  - 建议：①人工按 findings 台账 27 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（框架检查点自动消费后提醒即停）；②把斜杠组合简写（GET/POST/DELETE、200/SSRF、web/cli、env/verify）纳入锚点简写回退词表（既有 shorthand spec 的边界补全）；③锚点行按 knowledge-atlas 域锚点目录级放行规则逐页核查销账。

## 2026-12-08

### 浪费
- **API停滞廿三窗回落至14.9分钟创序列新低**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 5 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）896.0 秒约 14.9 分钟纯墙钟等待，为廿三窗序列（92→370→175.5→210.1→174.0→51.1→78.8→31.7→416.6→68.2→50.7→18.6→63.2→38.3→76.8→75.8→63.8→54.4→126.7→23.0→101.6→57.6→14.9）的最低位；零失败零金额损失，损失面全在墙钟。
  - 证据：数据摘要第 6 节 API 停滞聚合五行相加 213.0+62.1+141.0+163.5+316.4=896.0 秒；车道级日汇总三行（code-fix 275.0s/2run、code-review 141.0s/1run、evolution 479.9s/2run）与逐 run 相加精确自洽；抽 3 个 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）核对吻合：code-fix-1796580439（台账修复 run）stalls=3/max=74.6s、evo-1796581637（自进化复核 run）stalls=4/合计 316.4s/max=105.4s、夜审 code-review-1796572912（夜间全仓审查 run，2646 轮 2.09 小时）stalls=2/141.0s/max=78.5s；全窗最长单轮 105.4 秒远低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现与之吻合。
  - 调查评估：在台账修复批、夜审与自进化复核三车道暴露。已核实事实：合计按聚合行口径相加、抽 3 档案终态行逐项吻合；九 run 全部 success 终态、零 429/402 失败形态；摘要「在跑/无终态 1」即出窗前新起的 code-review-1796659259（正常夜审起点，非滞留残留）。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 57.6 已回落、本窗 14.9 再落，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作且本窗三车道均低于 30 分钟预算线、零预算告警。结论：有利走势留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；顺带推动 tasks 全勾滞留活跃区的 evo-add-run-stall-budget-warning 归档收尾（见可改进告警条目）。

### 失误
- （当日无）

### 可改进
- **main聚合提交推送通道缺位49提交滞留本地22小时**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：本地 main 分支领先远端 origin/main 49 个提交（最老为 12-07 02:13 本地的台账修复提交），全部为本窗 code-review 台账修复批及其 merge 与体检留痕，滞留本地约 22 小时未上 GitHub（最后成功推送停在 12-06T18:27Z 的 695e33cd9 自进化标记回写提交）——这批交付为单机孤本，远端备份缺失、协作不可见；框架仅在 daemon 重启对账时给过一次 WARNING，无告警升级、无自动续推。
  - 证据：git rev-list --count origin/main..main 实测 49，最老未推送提交 16c82745d（12-07 02:13:34 本地）；.git/FETCH_HEAD（12-07 17:20 本地 fetch 过）确认远端 main 确实停在 695e33cd9，非本地引用过时；fenix-harness.log 窗口内本仓推送相关日志仅 1 条且是 dsh-plugins 仓（另一项目仓）的 todo push 失败（12-06T18:55:23Z）——Fenix Harness 本仓窗口内零推送尝试、零推送失败；12-06T19:55:18Z 启动基分支对账 WARNING 原文「本地 main 领先 origin/main 48 个提交——存在未达远端的交付缺口，请人工核查是否对齐」，此后无任何动作，该缺口本窗继续增长至 49。
  - 调查评估：问题源：code-review-fix 台账修复批（窗口内约 47 个 fix 提交、3 个 merge 与体检留痕）在合回 main 后无通道推送。已核实事实：领先数、远端指针、fetch 新鲜度、窗口内推送尝试记录逐一度核。根因：main 聚合提交缺推送通道——spec 终态推送只在该 spec 终态流转时发生一次（code-review-fix 早已 pushed、后续批 merge 不再触发）；todo push 通道（todo.md 写后触发推送）只覆盖 todo.md 相关提交，窗口内最后一个 todo 提交已推成功；done 态推送退避续推（push-retry-recovery 能力页明文「status==done（pushed 不进分支）」）只收 done 态 spec——三类通道均不覆盖「已终态 spec 的后续 main 聚合提交」。与存量关系：dsh-plugins 项目仓同族缺口已立条（自进化条目台账 91b761057028，12-07 登记，「push 三连败静默放弃 52 提交滞留 4.6 天」，为 fetch-first 拒绝烧尽重试预算后静默放弃亚型），且本窗 evo-1796581637 复核已立项承接 spec add-push-rejection-classify-and-stall-alert（该 run 终态自述 SPEC_OK）；Fenix Harness 本仓实例是「零尝试静默滞留」亚型，为同族第二实证，两亚型共同指向「推送滞留无告警升级面」这一共性缺口。结论：系统性缺口，功能零损失但备份单点风险随滞留时长线性放大。
  - 建议：①推送面补「main 聚合提交」常规通道：已终态 spec 的后续 merge 或框架自动提交（体检留痕、自进化回写）滞留超阈值（如 1 小时）时自动续推一次或落 admin 信号；②启动对账「领先 N 提交」从一次性 WARNING 升级为 admin 信号（连续两拍领先即告警）；③随 add-push-rejection-classify-and-stall-alert 立项落地时把两仓两亚型一并纳入判据。

- **夜审全仓纯文本占比震荡55.1%再超线纪律节效果间歇**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：夜间全仓代码审查 run（code-review-1796572912，402 文件 2646 轮 2.09 小时）纯文本轮（无工具调用的模型回复轮）1457/2646 占 55.1%，回到输出纪律节落地前基线（50.5%-58.2%）区间；与 12-06 窗同型全仓样本 4.1% 相差 13 倍——纪律节（agents/code-review.md 的逐轮叙述性输出约束节，11-27 落地）对全仓形态的压降效果呈间歇震荡，非稳定有效也非稳定失效；code-fix 车道同窗 code-fix-1796583338 占 55.7% 为回潮单例。复发敞口为每窗千轮级无工具调用轮次的 token 空耗。
  - 证据：夜审终态 run_metrics turns=2646/text_turns=1457/model=glm-5.3-flash（input_tokens=1171 系父 run 编排层计量，轮数含子代理）；其 manifest（审查清单）实测 scope=full、402 文件、redispatch_of=None（全仓形态非续审）；全仓形态序列：12-01 窗 code-review-1795968205 1564 轮 6.6%、12-02 窗 code-review-1796054416 2309 轮 49.2%、12-06 窗 code-review-1796486672 1577 轮 4.1%、本窗 55.1%——文件量级相近（385/387/402）而占比高低交替；code-fix 侧 code-fix-1796583338 turns=115/text_turns=64（55.7%），同窗另两 code-fix run 仅 13.9%/21.6% 低位。
  - 调查评估：在夜审与 code-fix 台账修复批暴露，为输出纪律观察线（2026-11-27#输出纪律观察#1 起）第六窗回访。已核实事实：占比与 model 字段按档案终态行核对一致，scope 结构按 manifest 核实（排除「非全仓形态不可比」混淆）。止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降才转模型版本对照）不成立——全仓序列 6.6%→49.2%→4.1%→55.1% 高低震荡、无连续 3 轮无压降段，既不能转模型对照也不能判纪律节失效。根因未定、多假说并存：全仓父 run 的批派发叙述可能不在纪律节约束面（12-02 窗已留此假说）、模型输出行为波动、批次结构差异（2646 轮与 1564 轮形态不同）。code-fix 半边：1796583338 是 12-03 窗以来首个超线 run（其间多窗 8.8%-34.0% 低位），按同车道连窗口径记首窗。结论：震荡形态留痕，两车道均不触发处置条件。
  - 建议：继续按止损判据观察：下窗全仓夜审若再现占比 ≥45%，先核实该 run 批次结构与 daemon 提示词装载时点（排除场景差异假说）再评估「纪律节对全仓父 run 编排形态结构性无效」假说；code-fix 若下窗再命中即构成两连窗，届时按现行规则做模型对照与提示词收敛试验评估。

- **单run停滞越线告警积压8条无消费出口承接spec滞留**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：单 run API 停滞累计越线告警（run_stall_budget_warning，warning 级可见性信号：success 终态不豁免、纯留痕无处置动作）台账积压 8 条全部 handled=False：12-06T14:36 同秒批量 7 条加本窗新增 1 条——较上窗 7 条恶化；承接 spec evo-add-run-stall-budget-warning 的 tasks 4/4 全勾仍滞留 spec/changes/ 活跃区未归档。复发敞口为越线判据（单 run 累计停滞超 300 秒）每窗继续落新告警、只进不出。
  - 证据：admin_alerts.json（告警台账）实测 8 条 run_stall_budget_warning 全部 handled=False：9c399888c4ba、e73790c24416、2ff125039f41、198b04e44efb、e0cb3d772a94、667e8dfbc5ef、e5e1e3677022（12-06T14:36 同秒批量）与 82c350345965（本窗 12-06T18:55:56Z 新落，原文「run evo-1796581637 累计停滞 316s 越线（占墙钟 18.8%…rounds=279，stalls=4）」与该 run 档案终态行 stalls=4/合计 316.4 秒逐项吻合）；spec/changes/evo-add-run-stall-budget-warning/tasks.md 实测 4 项全勾零未勾；告警自身处置指引已写明「观察即可……本档纯留痕无处置动作」。
  - 调查评估：重述 2026-12-07#浪费#2 的告警半边（恶化：7 条→8 条），其停滞走势半边见浪费#1（回落至序列最低位）。已核实事实：8 条 handled 状态、新告警与档案终态行互证、tasks 全勾逐一度核。根因：告警面无消费出口——无随 run 归档的自动过期、无按日聚合，越线判据每窗必然产生新条目；承接 spec 全勾未归档，规则未走完入库收尾。与存量关系：与历史 info 级车道预算告警积压六窗才人工清账的先例同构；本窗未处理告警总量已降至 11 条（12-03 窗曾实测 95 条），人工清账节奏在改善，但该告警族的增长速度会持续抵消。结论：出口缺口确定性可修，量级随窗数线性增长。
  - 建议：①为 run_stall_budget_warning 定义常规出口：对应 run 档案已归档即自动收口告警，或按日聚合为单条；②随接受批次放行 evo-add-run-stall-budget-warning 归档收尾；③存量 8 条随出口落地一并出清。

- **蒸馏欠账docs-impact-declaration第4天major催办无人处置**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：docs-impact-declaration（帮助文档影响声明 spec）的知识蒸馏（归档件提炼知识页的车道）欠账进入第 4 天（登记 2026-12-04），窗内两拍 major 级催办告警落账均无人处置，归档件知识页持续缺位；该行 12-18 才满终局出口的 14 天龄期挂起线，按当前节奏将再空转约 10 天。
  - 证据：告警 8005d4376a32（12-06T16:02:02Z 落账，欠账 3 天）与 128a771c9527（12-07T16:02:10Z 落账，欠账 4 天，即窗末拍）均 handled=False；.fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-12-08；.fenix/knowledge-distill-pending.json 实测 batches=[]（无待蒸馏批次——上两窗建议的人工登记补蒸馏批次动作未发生，改判通道也因此无从解锁）；终局出口两通道（core/knowledge.py 的 TRANSIENT_MISATTRIBUTION_CAUSES 双证据改判需可重试路径、RETRY_SUSPEND_AFTER 14 天龄期挂起需龄期满足）按设计工作但该行两不沾。
  - 调查评估：重述 2026-12-07#可改进#2（恶化：第 3 天→第 4 天）。已核实事实：两拍告警、状态文件、pending 台账空逐一度核。根因同前窗：终局出口机制（evo-distill-retry-ledger-terminal-exit，已合入入库）闭环与事实修复之间留有空转窗——改判需先有人登记 pending 批次（人工动作）、挂起需等 12-18 龄期，「12-04 unrecognized_model 拒识已被历史同日 8 连成功证伪为瞬态」的既有结论不会自动应用。与存量关系：催办与 major 升级机制按设计工作；「瞬态词表且登记日后同车道有成功蒸馏证据即提前挂起」的机制小改进连续两窗未承接。结论：人工一次登记即可消解，持续空转纯因人工闭环未动。
  - 建议：人工登记一次 docs-impact-declaration 补蒸馏批次（归档件知识页随即补齐、催办止住、同时解锁改判通道）；或认可机制小改（cause 在瞬态词表且登记日后同车道有成功蒸馏证据的 active 行允许提前转挂起），随下次蒸馏车道交付顺带落地。

- **audit语义疑点52条零仲裁持续锚点悬空18处恒定**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：知识体检（knowledge audit，知识真相源周期巡检）的人工消费面持续积压：52 条语义疑点（知识页互相矛盾的 contradiction 50 条加 duplicate 2 条）零仲裁，人工仲裁登记文件仍不存在；锚点悬空行（知识页代码锚点指向不存在路径的登记行）18 处原样在档——窗末体检结果与 12-05、12-06 两轮逐字一致，欠账零收敛。
  - 证据：findings 台账 .fenix/knowledge_audit_findings.json 实测 52 条（escalated 27、exempt 20、suspected 5）；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）实测不存在；todo.md 锚点悬空行实测在档：行 800-812（11-28 批次 13 条）、行 1132（uidebug-annotation-loop 的 GET/POST/DELETE）、行 1145/1147/1149/1151（12-05 节 playgroup-panel 200/SSRF 等 4 页）、行 1172（adjudication-choices-registry 的 env/verify）；体检日志「audit 体检完成：修 0 / 转写 0 / 豁免 4 / 待人工 52 / 过 7」12-05、12-06、12-07 三轮逐字一致。
  - 调查评估：重述 2026-12-07#可改进#3（持续，连续多窗零进展）。已核实事实如上；按体检登记的 upsert 语义（发现集变化整行替换、页内发现清零整行摘除），行在档即最新一轮体检（12-07T16:02Z）仍发现全部悬空——本窗对全部锚点条目不判闭环。根因同前：语义矛盾仲裁与锚点修正只能人工执行（框架仅负责提醒与登记），每周一拍降频提醒已生效但欠账本体不动；斜杠组合简写（GET/POST/DELETE、200/SSRF、web/cli、env/verify）未被简写引用回退词表覆盖，逐轮重复登记。结论：人工欠账为主、判据补全为辅，双线零进展。
  - 建议：①人工按 findings 台账 27 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架自动消费后提醒即停；②把斜杠组合简写纳入锚点简写回退词表（既有 shorthand 交付的边界补全）；③锚点行按锚点目录级放行规则逐页核查销账。

- **env阻塞两面缺口连续第三窗未修本窗零复发**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：fast-track 恢复重入消费陈旧验证报告（伪影阻塞累积）与回执校验竞态归因盲区两面连续第三窗未修；本窗零 env 阻塞事件，零复发属窗内无 restart 高发窗事件、非防线生效。复发敞口为每次 restart 高发窗内的 env 阻塞伪影重演——首次实测 52 分钟烧 3 条 admin run 加 1 条 arbiter run。
  - 证据：core/pm_engine/verification/fastlane.py 窗口内零改动、全文仍无报告新鲜度校验（1459-1485 仍为既有受理指纹门）；core/admin_monitor.py:1734 env_fix_receipt_landed（env 修复回执落地校验器）判据原文仍为「STATE 迁移到预期终态 或 预期类型 run 文件 mtime≥created_at」两通道任一，无「复位被 fast-track 重入逆转」的竞态归因改判；窗口内 admin_monitor.py 唯一改动 7a9d703ed（code-fix 台账批提交，内容为静默窗次日臂、writeoff 计数分列、在飞 admin run 反证等）不触及回执校验。
  - 调查评估：重述 2026-12-07#可改进#1（其已合并 2026-12-05#可改进#1 与 #2）（持续）。已核实事实：两文件窗口内改动面与判据原文逐段读出。根因同前窗：恢复重入通道对「report 生成时刻早于修复 commit 时刻」零防御；回执校验器对「testing 迁移后紧跟机器冻结逆转」迁移对不做竞态归因。与存量关系：两面不在 evo-add-adjudication-choice-coverage-and-stale-nudge 交付面（tasks 只覆盖注册表扩桶、超时催办、测试与存量消化）；spec/changes/ 活跃区无承接 proposal。结论：两面确定性可修、建议方向未变。
  - 建议：①fast-track 恢复重入收尾推进前校验报告新鲜度（report 生成时刻早于该 spec 最近修复 commit 即拒消费、改派 verifier 实跑重验）；②回执校验窗内观察到「testing 段迁移后紧跟机器冻结写点的逆转迁移对」时改判「复位被竞态逆转」而非「处置标记无效」；两面可随 env 阻塞处置链下次交付顺带落地。

## 2026-12-09

### 浪费
- **API停滞第24窗微回升至20.1分钟，台账修复单run停滞16分钟占79%**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 3 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）1208.6 秒约 20.1 分钟纯墙钟等待，为廿四窗序列（…101.6→57.6→14.9→20.1）的回升第一窗；零失败零金额损失，损失面全在墙钟，其中台账修复 run 单 run 停滞 958 秒占其 57 分钟墙钟的 28.1%。
  - 证据：数据摘要第 6 节 api-stall 三行相加 957.9+63.2+187.5=1208.6 秒；抽 3 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）核对吻合：code-fix-1796662477（台账修复 run，31 条条目 fixed 30/skipped 1）stalls=11/合计 957.9s/max=200.7s、evo-1796660102（自进化复核 run）1 次 63.2s、evo-1796667145 2 次 187.5s；其余 5 个 run 终态行停滞均为 0（含夜审 code-review-1796659259 全程零停滞）；全窗最长单轮 200.7 秒低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现。
  - 调查评估：在 code-review 台账修复批与自进化复核两车道暴露。已核实事实：合计按摘要聚合行相加、3 run 档案终态行逐项吻合、停滞集中于 code-fix-1796662477 一个 run（占 79%）。该 run 同时触发本窗唯一一条新增单 run 越线告警（见可改进#1）。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据（夜审零停滞、429 仅三处短促被既有机制救回），不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 14.9 为序列新低、本窗 20.1 是回升第一窗，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作，本窗两车道日累计均远低于 30 分钟预算线、零预算告警。结论：微回升留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再回升即按 run_metrics 的 model 字段出停滞-限流时段对照报告。

- **外部停机排水守卫建议未落地，本窗唯一重启排水0秒靠时机零实损**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：12-07#浪费#1（维护窗口两次外部停机硬杀在飞 code-fix 批 worker，约 38 分钟 run 作废）的三项建议本窗复核均未落地；本窗 12-08 01:46 唯一一次重启排水 0 秒，零在飞 run 被杀纯属时机（凌晨批已收尾），「外部停机撞批在飞即再现」的敞口原样保留，复发单次代价参照上次实测约 38 分钟 run 作废加重派。
  - 证据：本窗唯一停机链：12-08T01:46:52Z「Shutting down...」→ 01:46:55Z「Drain finished after 0s, remaining runs: []」，无 SIGTERM 行（窗内全部 run 已于 02:55 前收尾，排水无对象）；admin.shutdown_drain_seconds（外部停机排水窗配置）在 .fenix/settings.json 与 agent-settings.json 均无显式配置（grep 零命中），12-07 窗重启警告自述的「调至 300」未执行；窗内台账修复批对 core/config.py 的提交（含 shutdown_drain 注释行）是 code-review 条目修复非该建议落地。
  - 调查评估：在 daemon 托管链暴露，为 2026-12-07#浪费#1 的持续重述（本窗零复发属批已收尾的时机非防线生效）。已核实事实：唯一重启的排水行、配置缺显式值、窗内 run 收尾时间线逐一度核。根因同上窗：planned restart 的 300 秒排水窗（evo-add-drain-inflight-run-protection 交付）只约束自愈链自身，外部 systemctl 停机走 admin.shutdown_drain_seconds=0 零排水，该配置建议未落地。与存量关系：本窗凌晨批次已自然收尾使重启无冲突对象，12-08 白天起的交互会话 WIP（见可改进#8）若遇同类外部停机仍裸奔。结论：敞口稳定、建议三条全部开放，重申不另立项。
  - 建议：重申 2026-12-07#浪费#1 三建议：①admin.shutdown_drain_seconds 显式调至 300；②迁移/维护类 runbook 增补「停机前检查批在飞」步骤；③cleanup_orphans 对停机杀死的批 worker worktree 落 WIP checkpoint 替代仅 preservation ref 锚引用。

### 失误
- （当日无）

### 可改进
- **单run停滞越线告警积压9条（8→9），承接立项滞留pending队列等人工接受**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：单 run API 停滞累计越线告警（run_stall_budget_warning，warning 级可见性信号：success 终态不豁免、纯留痕无处置动作）台账积压 9 条全部 handled=False，较上窗 8 条再增 1 条；承接条目已在 pending 队列（自进化复核立项的告警消费出口方案）滞留待人工接受，复发敞口为越线判据（单 run 累计停滞超 300 秒）每窗继续落新告警、只进不出。
  - 证据：admin_alerts.json（告警台账）实测 9 条单 run 越线告警全 handled=False：12-06T14:36 同秒批量 7 条与 82c350345965（12-06T18:55）为存量，新增 3c49ad4ce6d7（12-07T17:54:10Z 落账）指向本窗 code-fix-1796662477「累计停滞 958s 越线（占墙钟 28.1%，墙钟≈3413s）」与该 run 档案终态行 stalls=11/合计 957.9 秒逐项吻合；承接链实测：evo-1796660102（本窗自进化复核 run）复核输出立项「run-stall-warning-consumption-exit（单 run 停滞告警消费出口）」，对应条目 4ff9d350d19d 实测 status=pending 等人工接受；spec/changes/evo-add-run-stall-budget-warning（承接 spec）tasks 4/4 全勾仍滞留活跃区未归档。
  - 调查评估：重述 2026-12-08#可改进#3（恶化：8→9 条），并覆盖 2026-12-07#浪费#2 的告警半边。已核实事实：9 条 handled 状态、新增告警与档案终态行互证、承接条目 pending 状态、承接 spec 滞留逐一度核。根因同前窗：告警面无消费出口——无随 run 归档的自动过期、无按日聚合，越线判据每窗必然产生新条目；承接方案本窗已有立项动作但卡在接受闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户在设置页决定）。与存量关系：与历史 info 级车道预算告警积压六窗才人工清账的先例同构；本窗未处理告警总量 13 条（越线 9+蒸馏催办 3+散件 info 1），人工清账节奏在改善但该族增长会持续抵消。结论：出口缺口确定性可修，承接已在途、当前卡点是人工接受动作。
  - 建议：①在 dashboard 设置页自进化页签接受 4ff9d350d19d（run-stall-warning-consumption-exit）落「对应 run 档案已归档即自动收口告警或按日聚合」出口，并顺带归档 evo-add-run-stall-budget-warning；②存量 9 条随出口落地一并出清，或先行人工批量清账（底层停滞窗口均已翻页）。

- **蒸馏欠账docs-impact-declaration第5天，三拍major催办积压无人登记补蒸馏**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：docs-impact-declaration（帮助文档影响声明 spec）的知识蒸馏（归档件提炼知识页的车道）欠账进入第 5 天（登记 2026-12-04），窗内三拍 major 级催办告警全部挂账无人处置，归档件知识页持续缺位；按终局出口的 14 天龄期挂起线（12-18 到期）推算，若人工仍不动作将再空转约 9 天。
  - 证据：告警 8005d4376a32（12-06T16:02Z，欠账 3 天）、128a771c9527（12-07T16:02Z，欠账 4 天）、86a8be45137c（12-08T16:03Z，欠账 5 天）三拍全部 handled=False；.fenix/knowledge-distill-retry-state.json 实测 last_severity=major、last_reminded_date=2026-12-09；.fenix/knowledge-distill-pending.json 实测 batches=[]（无待蒸馏批次——既往多窗建议的人工登记补蒸馏批次动作持续未发生，双证据改判通道因此无从解锁）；终局出口两通道（core/knowledge.py 的 TRANSIENT_MISATTRIBUTION_CAUSES 瞬态词表双证据改判 + RETRY_SUSPEND_AFTER 14 天龄期挂起）按设计工作但该行两不沾。
  - 调查评估：重述 2026-12-08#可改进#4、2026-12-07#可改进#2（恶化：第 4→5 天，积压拍数 2→3）。已核实事实：三拍告警、状态文件、pending 台账空逐一度核。根因同前窗：12-04 的 unrecognized_model 拒识已被历史同日 8 连成功证伪为瞬态，但改判需先有人登记 pending 批次、挂起需等 12-18 龄期——机制闭环与事实修复之间的空转窗只能靠人工一次动作消解。与存量关系：终局出口（evo-distill-retry-ledger-terminal-exit）已合入入库按设计工作，催办与 major 升级机制正常；「瞬态词表且有同车道成功蒸馏证据即提前挂起」的机制小改进连续四窗未承接。结论：人工一次登记即消解，持续空转纯因人工闭环未动。
  - 建议：①人工登记一次 docs-impact-declaration 补蒸馏批次（归档件知识页补齐、催办止住、同时解锁改判通道）；或等 12-18 龄期挂起自然止拍；②机制小改（瞬态词表且登记日后同车道有成功蒸馏证据的 active 行提前转挂起）可随蒸馏车道下次交付顺带落地。

- **main推送通道缺位复现：一批顺带推送后新批43提交再滞留约23小时**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：本地 main 领先 origin/main 43 个提交（12-08 01:01 起的台账修复批及其 merge 与体检留痕），滞留至今约 23 小时未上远端——这批交付为单机孤本，备份缺失风险随滞留时长累积；上窗滞留的 49 个提交中约 6 个已被顺带推送带走，证明通道问题不在推送能力而在触发面，新聚合提交滞留同族缺口原样复发。
  - 证据：git rev-list --count origin/main..main 实测 43，origin/main 指针已推进到 d4bf6d451（12-08 00:42「[fenix] evolution: 自进化标记回写」）——上窗条目点名的 12-07 02:13 起存量已随该次推送上远端；最老未推送提交 7e9711669 等位于 12-08 01:01-01:07（台账修复批），最新 f8b2e0f96（02:55 merge）；todo-marker-commit-on-write 能力页载 todo 写后后台推送通道——d4bf6d451 即 todo 标记提交，写后推送顺带带走整批；01:01 起的批无 todo 触发、spec 终态推送不覆盖（code-review-fix 早已终态），滞留至今。
  - 调查评估：重述 2026-12-08#可改进#1（部分好转+缺口原样）：上窗的「49 提交滞留」已被一次 todo 通道顺带推送消解大半，但 01:01 起的新批再滞留 23 小时——同一根因（main 聚合提交无常规推送通道，仅 todo push 等偶发通道顺带覆盖）的复发实证。已核实事实：领先数、origin/main 指针、最老未推送提交时间、todo 通道语义逐一度核。与存量关系：本窗 evo-1796660102 复核对上窗该条目裁「不立项，同主题 add-push-rejection-classify-and-stall-alert 草稿在途且现势已自愈」——「现势已自愈」的判断被新批滞留部分推翻（顺带推送属偶发非修复），该承接种子（91b761057028/dsh-plugins 仓登记、add-push-rejection-classify-and-stall-alert 立项）仍在 pending/drafts 等接受，方向仍正确且应把 Fenix Harness 本仓「零尝试静默滞留」亚型一并纳入。结论：系统性缺口第三窗持续，功能零损失、备份单点风险线性放大。
  - 建议：①随接受批次放行 add-push-rejection-classify-and-stall-alert 时把 Fenix Harness 本仓亚型纳入判据，落「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」通道；②短期可人工手动 git push 一次出清 43 提交存量。

- **夜审全仓纯文本占比48.8%续震荡跌破初筛线，区间未收敛处置条件不成立**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：夜间全仓代码审查 run（code-review-1796659259，402 文件 2250 轮 53.5 分钟）纯文本轮（无工具调用的模型回复轮）1097/2250 占 48.8%，较上窗 55.1% 回落且跌破 50% 初筛双条件线，但仍处纪律节落地前基线区间（49.2%-58.2%）下沿——输出纪律节（agents/code-review.md 逐轮叙述性输出约束）对全仓形态的压降效果震荡未收敛；每窗千轮级无工具调用轮次的 token 空耗敞口原样。
  - 证据：本窗夜审档案终态 run_metrics turns=2250/text_turns=1097/model=glm-5.3-flash（零停滞、零 429、402/402 文件全覆盖 82 条发现——交付面健康）；全仓形态序列回源逐一度核：12-01 窗 code-review-1795968205 1564 轮 6.6%、12-02 窗 code-review-1796054416 2309 轮 49.2%、12-06 窗 code-review-1796486672 1577 轮 65 纯文本 4.1%（本次抽核吻合）、12-08 窗 code-review-1796572912 2646 轮 1457 纯文本 55.1%（本次抽核吻合）、本窗 48.8%；同窗 code-fix 车道 3 run 纯文本占比 15.2%/17.9%/26.5% 全部低位。
  - 调查评估：重述 2026-12-08#可改进#2（持续，方向略好转但区间未收敛）。已核实事实：本窗占比与历史四个全仓样本按档案终态行重新回源（含对上窗引用的 55.1% 与 12-06 窗 4.1% 的抽核复核，数值吻合）。止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降才转模型版本对照）不成立——序列高低震荡无连续 3 轮无压降段，既不能转模型对照也不能判纪律节失效。根因未定、多假说并存：全仓父 run 的批派发叙述不在纪律节约束面（12-02 窗留痕假说）、模型输出行为波动、批次结构差异，不预设。与存量关系：evo-add-review-lane-text-turn-convergence 已归档入库；收敛试验承接种子已被保留清理删除（12-02 窗结论），模型对照通道仍无承接。结论：震荡留痕，零代码动作；code-fix 半边本窗三 run 全低位、正面信号维持。
  - 建议：继续按止损判据观察；随接受批次重建收敛试验承接条目（原种子已被清理删除），使全仓形态若再现连续无压降时有模型对照通道可走。

- **audit语义疑点52条零仲裁持续；锚点悬空行全部摘除且UpdatePanel真悬空锚点已修（半边好转）**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：知识体检（knowledge audit，知识真相源周期巡检）的人工消费面：52 条语义疑点（contradiction 知识页互斥 50 + duplicate 2）零仲裁持续，仲裁登记文件至今不存在，escalated 27 条最长龄期 66 天；锚点悬空半边实质好转——todo 登记行已全部摘除，12-01 窗核实的真悬空例 UpdatePanel.tsx 锚点已修正入库。
  - 证据：findings 台账 .fenix/knowledge_audit_findings.json 实测 52 条（escalated 27/exempt 20/suspected 5，contradiction 50+duplicate 2、anchor 类零条）；仲裁文件 .fenix/knowledge_audit_arbitration.json 实测不存在；todo.md 第 4 行聚合提醒「27 条待人工仲裁（最长龄期 66 天）……已降频为每周一拍、欠账仍在」；最新体检日志 12-08T16:03Z「修 0 / 转写 0 / 豁免 4 / 待人工 52 / 过 7」与前三轮逐字一致；锚点半边：spec/knowledge/domains/daemon-runtime/auto-update.md 第 39 行现指向 core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx（实测存在的正确路径，git -S 追溯该字符串经体检留痕提交 b2381a335 于 12-09 00:03 本地入库），todo「锚点悬空」现行登记行 grep 零命中。
  - 调查评估：重述 2026-12-08#可改进#5、2026-12-07#可改进#3（部分好转+持续）：语义疑点半边连续多窗零进展（escalated 27 恒定、仲裁文件从未创建），锚点悬空半边本窗清零——todo 行全部摘除且真悬空例已修正，符合体检 upsert 语义（页内发现清零整行摘除）。锚点清零的动作归属未定（人工交互会话修正混入体检留痕提交 vs 体检自动修复——体检日志「修 0」口径不含锚点，不预设）；斜杠组合简写（GET/POST/DELETE、env/verify 等）未被简写回退词表覆盖的判据缺口无新复发（本轮体检已不再报，方式未核实）。根因（语义半边）：仲裁只能由人工按指纹登记，用户侧持续未执行，属人工闭环缺失非框架缺陷。结论：锚点欠账已大头出清，语义矛盾悬置是剩余主欠账。
  - 建议：①人工一次性按 findings 台账 27 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架检查点自动消费后提醒即停；②锚点清零的动作归属与斜杠组合形态是否需补词表，在下窗体检若复报时一并核查。

- **env阻塞两面缺口连续第四窗未修，本窗承接已立项待接受（持续）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：fast-track 恢复重入消费陈旧验证报告（伪影阻塞累积）与回执校验竞态归因盲区两面连续第四窗未修；本窗零 env 阻塞事件零复发（窗内无 restart 高发窗事件、非防线生效），复发敞口为首次实测的 52 分钟烧 3 条 admin run 加 1 条 arbiter run 同型重演；差异是本窗自进化复核已对立项承接种子完成裁决。
  - 证据：core/pm_engine/verification/fastlane.py 窗内唯一改动 a43b729f7（12-08 01:38 code-review 台账修复：回落回写宽捕 Exception+抛穿前回写上一轮报告）不触及报告新鲜度校验（1459-1485 受理指纹门原样）；core/admin_monitor.py:1734 env_fix_receipt_landed（env 修复回执落地校验器）判据窗内零改动、无「复位被 fast-track 重入逆转」的竞态归因改判；承接实测：evo-1796660102 复核输出立项「fasttrack-freshness-gate-receipt-race-attribution」（对应 pending 条目 5acdd348d1f1/6d204378abf0 实测 status=pending）。
  - 调查评估：重述 2026-12-08#可改进#6、2026-12-07#可改进#1（持续+承接进展）。已核实事实：两文件窗内改动面逐条读出（a43b729f7 为台账条目修复非两面修复）、承接条目 pending 状态核实。根因同前窗：恢复重入通道对「report 生成时刻早于修复 commit 时刻」零防御；回执校验器对「testing 迁移后紧跟机器冻结写点的逆转迁移对」不做竞态归因。与存量关系：两面不在 evo-add-adjudication-choice-coverage-and-stale-nudge 交付面；本窗复核立项把建议转为正式种子，当前唯一卡点是接受闸门。结论：确定性可修、承接在途，待人工接受后自然闭环。
  - 建议：在 dashboard 设置页自进化页签接受 env 阻塞承接条目（fasttrack-freshness-gate-receipt-race-attribution），落地「恢复重入前校验报告新鲜度改派 verifier 实跑」与「回执校验窗内竞态逆转对改判归因」两面。

- **散件升级处置闭环后尾账3条告警未联动清账（处置中标记×2+info留痕×1）**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：主树 untracked 散件（未跟踪文件）滞留升级事件已于窗内被 Administrator 处置闭环（7 个散件收编入库、指纹消失、盘点复位），但其链上 3 条关联告警仍挂账：处置中标记 2 条与 info 留痕首现 1 条，将继续挂超期提醒面；「问题已解、告警不灭」家族的处置闭环半边再添实例（单次代价 3 条人工清账，先例为 12-03 窗该族曾积压至 15 条）。
  - 证据：处置闭环实锤：日志 12-07T17:58:43Z「处置终态（result=resolved）已回写信号 handled=true（id=8b0265d5014d，maintree_untracked_stray_escalated）」，源升级信号已联动清账；收编提交 7add59b0b 与 9635e0aa7（均 12-08 01:57，docs/plans 两份对标报告与 _inbox/pending 5 份投递件）；admin-fenix-harness-1796666050 处置结论自述「7 个散件均已入库、指纹已消失、盘点状态自动复位」。尾账实锤：处置中标记 a2d2eb1358f2（12-07T17:54:10Z）与 b2d27d6cd763（17:58:43Z）handled=False，info 留痕 61c396a5d7e6（12-06 首现提示，自述「仅留痕」）handled=False。
  - 调查评估：在本窗 maintree_untracked_stray_escalated 升级链（主树未跟踪文件滞留超阈值的升级处置链）收尾时暴露。已核实事实：处置回写日志、两条收编提交、三条尾账 handled 状态逐一度核；源 signal 已清而 disposition 类标记与 info 留痕未清。根因：告警生命周期联动（admin-ops 域「告警台账 disposition 闭合通路矩阵」含处置收尾 run 组联动）已覆盖源 signal 回写，但处置中标记在 run 终态后的收口与 info 留痕类的终局出口未覆盖本形态——处置中标记滞留是历史已知形态（12-03 窗 15 条先例），info 留痕类无终局出口同属已知。与存量关系：与「归档 spec 冻结告警不联动」「散件 WIP 链上悬置」同族，机制种子 bff2ae6556ae（归档撤销终态联动）与 c1a2beb174b7（失效升级收口）仍在 pending 队列；本例触发面（处置收尾联动对 disposition 标记的遗漏）为同族补充证据非新缺口。结论：量级小、家族证据再增一条，随既有种子立项一并覆盖。
  - 建议：①把处置收尾 run 组联动扩展到同链 disposition 处置中标记（run 已有终态 resolved 即自动收口标记留痕）；②untracked info 留痕告警补终局出口（指纹消失复位时联动清账）；③短期人工把 3 条尾账按先例清账（注记指向收编提交 7add59b0b/9635e0aa7）。

## 2026-12-11

### 浪费
- **API停滞第25窗回升至78.2分钟，双车道越30分钟预算线**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：窗口内 9 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）4691.8 秒约 78.2 分钟纯墙钟等待，为廿五窗序列（…126.7→23.0→101.6→57.6→14.9→20.1→78.2）的回升第一窗；code-fix 与 code-review 两车道日累计双双越过 30 分钟预算线。零失败零金额损失，损失面全在墙钟。
  - 证据：数据摘要第 6 节车道级日汇总三行相加：code-fix 2019.0s/3run、code-review 2286.4s/1run、evolution 386.4s/2run＝4691.8s；抽 3 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）核对吻合：code-fix-1796841713（code-review 台账修复 run）stalls=13/合计 1390.2s/max=235.8s、code-fix-1796847572 stalls=6/481.1s、code-fix-1796852477 stalls=2/147.7s/max=87.4s；全窗最长单轮 235.8 秒低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现与之吻合；车道预算告警 c5b176aaa9c1（车道 API 停滞日累计超阈值信号）2026-12-09T21:13Z 落账 lane=code-fix 当日 1871s。
  - 调查评估：在 code-review 台账修复批与夜间全仓审查两车道暴露。已核实事实：合计按车道日汇总相加重算、3 run 档案终态行逐项吻合；本窗两次陈旧自愈重启（21:40 与 22:27，本地 12-10）排水均 0 秒、零在飞被杀。两个初筛离群 run 判读：code-fix-1796841713 时长 5118.5 秒为组中位（1587.4 秒，即 code-fix-1796852477 本身）的 3.2 倍，实为修 30 条台账条目加全量回归 1524 项通过（2 分钟）的大批合法工作时长，停滞仅占墙钟 27.2%，非纯浪费；code-fix-1796852477 档案终态 turns=316（摘要初筛口径 168，口径差异未核实不影响判定）同为 30 条大批量驱动。本窗最重要旁证：夜审 run code-review-1796832081 于 18:11:06Z 因 bigmodel 429 限流换道 deepseek-flash，换道后 992 个 API 往返零停滞（最长 44 秒），而换道前 glm 段停滞 21 次 2286.4 秒——同一 run 前后两段停滞从 21 次降到 0 次，为「provider 限流/拥塞」假说提供迄今最强自然对照（既往多假说口径：网关排队、长上下文、本地网络、provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），但单样本仍不裁决单因。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 20.1 为回落、本窗 78.2 是回升第一窗，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作；deepseek 账户已恢复可用（11-28 至 12-01 窗曾 402 欠费连杀多 run，本窗换道即成功），既往「402 冷却摘除」建议的运营半边已消解。结论：回升第一窗留痕，零代码动作；code-review 车道越线未落告警账的漏拍归因见可改进#1。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再回升即按 run_metrics 的 model 字段出停滞-模型对照报告（本窗 glm 段与 deepseek 段的自然对照已是现成模板）；人工批量清账单 run 越线告警见可改进#2。

### 失误
- （当日无）

### 可改进
- **换道run终态计量只记末段，停滞两告警面漏报前段（第二例）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：夜审 run 前段（glm-5.3-flash 段）停滞 2286.4 秒（38.1 分钟）已超 30 分钟车道预算线、也远超单 run 300 秒越线，但车道预算告警与单 run 越线告警双双零落账——两个告警面对经历 provider 换道的 run 的前段停滞系统性失明；11-28 窗同型一例（code-review-1795881796），构成 12-01 窗预设「连续两窗超线无告警则查漏拍根因」的达成，本窗已定位到代码级根因。
  - 证据：夜审 code-review-1796832081 终态 run_metrics 行 latency_stalls=0、latency_stall_total_seconds=0.0、model=deepseek-flash、duration_s=1837.4（只含 18:11 换道后的末段）；同一档案 result 行 duration_ms=7782904（全程约 2.16 小时）、事件侧停滞 21 次 2286.4 秒（数据摘要第 6 节）；告警扫描面判据注释 core/admin_monitor.py:5084「判据（终态 run_metrics 行 latency_stall_total_seconds）」——取数源即被末段覆盖的终态行；告警台账 15 条未处理中无该 run 的任何停滞告警；11-28 窗漏拍 run code-review-1795881796 同为 429 换道 run（12-01 窗核实该日全天零落账）。对照：未换道 run 的落账正常（12-04 planner-judge 1995s、本窗 code-fix 1871s 均落账）。
  - 调查评估：在夜间审查车道（run code-review-1796832081）暴露，为 2026-11-28 窗「code-review 车道越线未落账」的第二例，两例共同点是均经历 429 换道。已核实事实：终态行与事件侧两源数字、扫描面取数源注释、台账缺告警、历史同型逐一度核。根因可裁决：run 换道时计量段重置，终态 run_metrics 只写末段指标，前段（glm 段）的 21 次 2286.4 秒停滞只存在于事件侧；而车道预算告警（lane_stall_daily_budget）与单 run 越线告警（run_stall_budget_warning）扫描面均按终态行聚合（admin_monitor.py:5084 与 :4863/:4902 同源），换道 run 的前段停滞因此不进任何告警面。这也解释了数据摘要 api-stall 聚合（事件侧 2286.4s）与该 run 终态行（0.0）的口径分叉。与存量关系：cost-observability 域能力页「单 run 停滞累计越线告警——判据纯函数单源、终态时长双源」与车道日累计记账（evo-add-lane-stall-daily-budget-accounting 已入库）均以终态行为单源，属既有交付面的计量覆盖缺口非新能力；12-01 窗的漏拍调查当时因「已翻页、单日现象」降级留档，本窗第二例加代码级证据使根因从假说升级为裁决。结论：确定性可修，漏报面随每次换道复发（本窗换道 1 次即漏报 38.1 分钟），量级与换道频次正相关。
  - 建议：换道时把前段停滞累计并入终态 run_metrics（新增累计字段或将末段行累加前段值），使车道预算与单 run 越线两个告警面恢复可见性；告警面侧可加对账兜底（事件侧停滞合计与终态行不一致时按事件侧计入）；顺带统一摘要 api-stall 聚合与终态行的口径注记。

- **单run停滞越线告警积压15条（9→15恶化），出口承接仍滞留**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：单 run API 停滞累计越线告警（run_stall_budget_warning，warning 级可见性信号：success 终态不豁免、纯留痕无处置动作）台账积压 15 条全部未处理，较上窗 9 条再增 6 条，其中含每日自省 run 自身（review-2026-12-10 停滞 345 秒占其墙钟 49.3%）——出口缺口下越线判据每窗必然产生新条目、只进不出，承接方案在 pending 队列滞留待人工接受。
  - 证据：admin_alerts.json（告警台账）实测 15 条该族告警全部 handled=False：12-06T14:36 同秒批量 7 条（9c399888c4ba 等）与 82c350345965、3c49ad4ce6d7 为存量，12-08 新增 b6fde5e7e370（evo-1796753321 停滞 571s）与 31d378354bf2（code-fix-1796758373 停滞 976s），本窗新增 4 条——8952958b2553（run review-2026-12-10，每日自省 run 自身，停滞 345s 占墙钟 49.3%）、b57922d4a376（evo-1796841416 停滞 316s）、ef34e6fbc870（code-fix-1796841713 停滞 1390s）、ac239be05c36（code-fix-1796847572 停滞 481s）；承接条目 4ff9d350d19d（run-stall-warning-consumption-exit，单 run 停滞告警消费出口方案，12-09 窗自进化复核立项）实测仍 pending；承接 spec evo-add-run-stall-budget-warning 仍滞留 spec/changes/ 活跃区（本窗复核）。
  - 调查评估：在告警生命周期消费面暴露，重述 2026-12-09#可改进#1（恶化：9→15 条）。已核实事实：15 条 handled 状态逐条读出、新增 4 条与对应 run 档案停滞值吻合、承接条目与承接 spec 滞留状态核实。根因同前窗：告警面无消费出口（无随 run 归档的自动过期、无按日聚合），越线判据每窗必然落新条；承接出口方案已立项但卡在接受闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户在设置页决定）。同族旁证：接受闸门最近一次接受批次为 12-05T01:44（items.jsonl 实测 3 条 decided_at），此后约 6 天零接受，pending 队列现存 15 条（12-09 窗 24 条→15 条的缩减系保留清理配额动作非接受消费，多个机制种子随清理消失的历史模式再现）。与存量关系：与历史 info 级车道预算告警积压六窗才人工清账的先例同构；散件类尾账有证据更正——12-09#可改进#7 点名的处置中标记 a2d2eb1358f2 与 b2d27d6cd763（Administrator 处置中标记）实测 handled=True 且 handled_at 为 2026-12-07T17:58:43（处置收尾联动自动收口，早于该条目落笔），该条目的「handled=False」陈述与台账不符，予以更正；散件类仍挂 2 条——61c396a5d7e6（主树 untracked 散件超阈值滞留 info 留痕，12-06）与 35b4f956cf8d（maintree_stray_wip_stale 处置中标记，12-08，主树现 git status 干净即问题已解）。结论：一次人工批量清账加放行承接条目即可双线出清，持续积压纯因人工闭环未动作。
  - 建议：①人工批量清账 15 条越线告警（底层停滞窗口均已翻页，清账注记指向对应 run）连同散件尾账 2 条（61c396a5d7e6、35b4f956cf8d，注记主树已净）与新落车道预算告警 c5b176aaa9c1；②在 dashboard 设置页自进化页签接受 4ff9d350d19d 落「对应 run 档案已归档即自动收口或按日聚合」出口，并顺带归档 evo-add-run-stall-budget-warning。

- **main聚合提交推送通道缺位三窗持续，60提交滞留约21小时**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：本地 main 领先远端 origin/main 60 个提交（12-10 02:58 起的 code-review 台账修复批及其 merge 与体检留痕），滞留至今约 21 小时未上 GitHub——这批交付为单机孤本，备份缺失风险随滞留时长累积；12-10 00:01 至 00:13 的 todo 与自省提交刚被 todo 写后推送通道顺带带走，其后无 todo 类提交的批再次滞留，同族缺口第三窗持续。
  - 证据：git rev-list --count origin/main..main 实测 60；origin/main 指针为 10a2ccf08（12-10 00:13 本地的每日自省提交，FETCH_HEAD 同步确认非本地引用过时）；最老未推送提交 6c37f2bb8（12-10 02:58 本地，code-review 台账修复批），最新 d5ab289ab（12-11 00:00 体检留痕）；12-10 02:58 至 06:22 的批含约 55 个 fix 提交与 merge f67beef17；本窗窗口内该仓零推送尝试零推送失败（fenix-harness.log 无相关行）。
  - 调查评估：在 main 聚合提交推送面暴露，重述 2026-12-09#可改进#3（持续：43→60 提交）。已核实事实：领先数、远端指针、fetch 新鲜度、最老滞留提交、窗口内零推送尝试逐一度核。根因同前两窗：main 聚合提交无常规推送通道——spec 终态推送只在该 spec 终态流转时发生一次（code-review-fix 早已终态），todo push 通道只覆盖 todo 相关提交且属偶发顺带（本窗 00:13 提交被推走即为顺带实证），已终态 spec 的后续 merge 与框架自动提交（体检留痕）无触发面。与存量关系：承接链在途——条目 91b761057028（push 三连败静默放弃登记，dsh-plugins 仓同族）与立项种子 add-push-rejection-classify-and-stall-alert 滞留 pending 队列；12-09 窗复核「现势已自愈」的判断被本窗 60 提交滞留再次推翻（顺带推送属偶发非修复）。结论：系统性缺口第三窗，功能零损失、备份单点风险线性放大；人工一次 git push 即可出清存量。
  - 建议：①短期人工 git push 一次出清 60 提交存量；②随接受批次放行 add-push-rejection-classify-and-stall-alert，落「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」通道，并把 Fenix Harness 本仓「零尝试静默滞留」亚型纳入判据。

- **蒸馏欠账docs-impact-declaration第7天，major催办5拍积压（恶化）**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：docs-impact-declaration（帮助文档影响声明 spec）的知识蒸馏（归档件提炼知识页的车道）欠账进入第 7 天（登记 2026-12-04），窗末第 5 拍 major 级催办落账全部无人处置，归档件知识页持续缺位；按终局出口的 14 天龄期挂起线（12-18 到期）推算，人工不动作还将空转约 7 天。
  - 证据：告警台账实测 5 拍该族催办全部 handled=False：8005d4376a32（12-06T16:02）、128a771c9527（12-07）、86a8be45137c（12-08）、1c95d8aae715（12-09）、be6efc3a4a6c（12-10T16:00，原文「docs-impact-declaration（登记 2026-12-04，欠账 7 天）；升级为 major」）；.fenix/knowledge-distill-pending.json 实测 batches=[]（无待蒸馏批次——既往多窗建议的人工登记补蒸馏批次动作持续未发生）；终局出口两通道仍在位：core/knowledge.py:1998 TRANSIENT_MISATTRIBUTION_CAUSES 瞬态词表双证据改判与 :2004 RETRY_SUSPEND_AFTER 14 天龄期挂起（本窗复核常量在档）。
  - 调查评估：在蒸馏车道消费面暴露，重述 2026-12-09#可改进#2、2026-12-08#可改进#4（恶化：第 5→7 天，积压 3→5 拍）。已核实事实：五拍告警、pending 台账空、终局出口常量逐一度核。根因同前窗：12-04 的 unrecognized_model 拒识（CLI 不识别模型名的报错形态）已被历史同日 8 连成功证伪为瞬态，但双证据改判需先有人登记 pending 批次（人工动作）、龄期挂起需等 12-18——机制闭环与事实修复之间的空转窗只能靠人工一次动作消解。与存量关系：终局出口（evo-distill-retry-ledger-terminal-exit，已合入入库）按设计工作；「瞬态词表且登记日后同车道有成功蒸馏证据即提前转挂起」的机制小改进连续六窗未承接。结论：人工一次登记即消解，持续空转纯因人工闭环未动。
  - 建议：①人工登记一次 docs-impact-declaration 补蒸馏批次（归档件知识页补齐、催办止住、同时解锁改判通道）；或等 12-18 龄期挂起自然止拍；②机制小改（瞬态词表且登记日后同车道有成功蒸馏证据的 active 行提前转挂起）随蒸馏车道下次交付顺带落地。

- **audit语义疑点52条零仲裁持续，env/verify简写锚点复报（更正）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：知识真相源体检（对 spec/knowledge 规则冲突与过期项的自动巡检）的 52 条语义疑点（知识页互相矛盾的 contradiction 50 条加 duplicate 2 条）零仲裁持续，仲裁登记文件至今不存在，escalated 27 条最老龄期 66 天；同时更正上窗一个判断：env/verify 斜杠简写锚点悬空在 12-10 体检复报且 12-11 体检后登记行仍在档，上窗「判据缺口无新复发、本轮体检已不再报」的结论被推翻。
  - 证据：findings 台账 .fenix/knowledge_audit_findings.json 实测 52 条（escalated 27/exempt 20/suspected 5，最老 first_seen 2026-09-30）与 12-08、12-09 两窗逐字一致；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）实测不存在；todo.md 头部聚合提醒「27 条待人工仲裁（最长龄期 66 天）……已降频为每周一拍、欠账仍在」；env/verify 复报实锤：todo.md 2026-12-10 节「audit 待人工发现：spec/knowledge/domains/admin-ops/adjudication-choices-registry.md：锚点悬空: env/verify」行在档（第 1340 行），12-11 00:00 体检留痕提交 d5ab289ab 后该行未被摘除，且源文件第 70 行反引号描述段中的 env/verify 简写原样在位；12-11 00:00 体检仅落 log.md 一行留痕、todo 零新行（发现集无变化）。
  - 调查评估：在知识体检的人工消费面暴露，重述 2026-12-09#可改进#5、2026-12-08#可改进#5（语义半边持续），并按「发现既有条目归因有误时以新条目显式更正」纪律更正上窗的「不再报」判断（不回改历史原文）。已核实事实：findings 计数与最老龄期、仲裁文件存在性、env/verify 行在档状态、12-11 体检留痕内容逐一度核；按体检登记的 upsert 语义（发现集变化整行替换、页内发现清零整行摘除），行在档即最新一轮体检仍发现该悬空。根因同前：语义矛盾仲裁与斜杠简写判据补全只能人工/框架侧执行，用户侧持续未登记仲裁；简写引用回退（evo-knowledge-anchor-inline-shorthand-resolution，12-05 落地）的词表未覆盖 env/verify、GET/POST/DELETE 等斜杠组合形态，逐轮重复登记。与存量关系：体检与提醒机制按设计工作（12-11 体检照常完成、降频节拍生效）；上窗核实的真悬空例 UpdatePanel.tsx 已修正且 todo 锚点行一度清零，本窗 env/verify 是该判据缺口的残余复发点。结论：语义仲裁零进展持续，简写判据缺口需一次词表补全而非逐页人工核查。
  - 建议：①人工一次性按 findings 台账 27 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架自动消费后提醒即停；②把 env/verify、GET/POST/DELETE 等斜杠组合简写纳入锚点简写回退词表（既有 shorthand 交付的边界补全），使该类登记不再逐轮复发。

- **env阻塞两面缺口连续第五窗未修，本窗零复发属平静**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：fast-track 恢复重入消费陈旧验证报告（伪影阻塞累积）与回执校验竞态归因盲区两面连续第五窗未修；本窗零 env 阻塞事件零复发（窗内无 restart 高发窗事件、非防线生效），复发敞口为首次实测的 52 分钟烧 3 条 admin run 加 1 条 arbiter run 同型重演。
  - 证据：core/pm_engine/verification/fastlane.py 窗口内零改动，全文仍无「报告新鲜度校验」逻辑（1479-1483 仍为既有受理指纹门）；core/admin_monitor.py 的 env_fix_receipt_landed（env 修复回执落地校验器）判据窗内零改动、无「复位被 fast-track 重入逆转」的竞态归因改判；承接条目 5acdd348d1f1 与 6d204378abf0（fasttrack-freshness-gate-receipt-race-attribution 两条，12-09 窗自进化复核立项）实测仍 pending 等人工接受。
  - 调查评估：重述 2026-12-09#可改进#6、2026-12-08#可改进#6（持续）。已核实事实：两文件窗内改动面逐段读出（本窗 core 提交为 code-review 台账修复批与文档件，均不触及两面）、承接条目 pending 状态核实。根因同前：恢复重入通道对「report 生成时刻早于修复 commit 时刻」零防御；回执校验器对「testing 迁移后紧跟机器冻结写点的逆转迁移对」不做竞态归因。与存量关系：两面不在 evo-add-adjudication-choice-coverage-and-stale-nudge 交付面（该 spec 已合回入库，tasks 只覆盖注册表扩桶、超时催办、测试与存量消化）；12-05 接受批次物化的 evo-add-freeze-inflight-repair-mutex 与 evo-fix-fastlane-reverify-repair-visibility 两个 spec 已在 spec/changes/ 活跃区（12-05T01:44 接受、已物化），但尚未实施归档，也不覆盖两面。结论：确定性可修、承接在途，当前唯一卡点是接受闸门与实施排期。
  - 建议：在 dashboard 设置页自进化页签接受 env 阻塞承接条目（5acdd348d1f1、6d204378abf0），落地「恢复重入前校验报告新鲜度改派 verifier 实跑」与「回执校验窗内竞态逆转对改判归因」两面。

- **preflight秒死run档案无终态行，被启动清扫补interrupted记账分叉**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：一个 code-fix run 因派发前连通预检失败（DNS 探测超时的止损拦截，按设计工作）2.5 秒秒死后，档案 jsonl 只有 2 行（provider_marker 加 interrupted），日志侧却已有 terminal=error 的 run_metrics 记账——runs 统计按档案终态行把它记为「其他终态 1」而非失败，真实死因被统计面口径吞掉；单次损失仅 2.5 秒空 run，但属「档案终态与记账终态分叉」家族新变体，复发敞口为每次连通预检拦截都产出一个口径失真样本。
  - 证据：run 档案 .fenix/runs/archive/code-fix-1796850681.jsonl 全文仅 2 行：provider_marker 与 interrupted（reason=startup terminal-state sweep，21:41:04）；日志链：2026-12-09T21:11:23.635Z「派发前连通预检失败，本轮派发顺延（reason=dns_probe_failed; lane=code-fix; run_id=code-fix-1796850681; host=open.bigmodel.cn）」→ 同秒 run_metrics 行 terminal=error（duration 2.511s、0 轮）→ 21:11:23.645Z ERROR「code-fix run 失败（run code-fix-1796850681）: dispatch deferred: connectivity preflight failed」（本窗唯一 ERROR，与数据摘要第 4 节吻合）→ 21:40:56 陈旧自愈重启 → 21:41:04 启动清扫补写 interrupted；数据摘要 runs 统计「失败: 0、其他终态: 1」即此件按档案行归类；批链 rollup（21:35:53）runs=4、resolved=102 显示同批后续救回正常。
  - 调查评估：在 code-fix 派发前连通预检（lane_preflight，派发前对 provider host 做 DNS/连通探测的止损面）拦截路径暴露。已核实事实：档案两行构成、日志三行时序、runs 统计口径、批链救回逐一度核；预检拦截本身按设计工作（DNS 故障时阻止无效派发，后续同批 run 正常收尾）。根因分层：preflight 秒死路径只写日志侧 run_metrics 与 ERROR，不落档案终态事件行（档案转写仅剩 provider_marker）；30 分钟后 daemon 陈旧自愈重启，启动清扫（startup terminal-state sweep，daemon 启动时对尾部无终态 run 档案补写 interrupted 的扫描，liveness.py sweep_runs_without_terminal_state——11-04 窗代码级结论：判据只有「尾部无终态事件」）对「日志侧已有终态记账但档案无终态行」的 run 补写 interrupted，档案侧与记账侧各执一词。与存量关系：2026-11-06 窗蒸馏档案裂两份（归档侧 interrupted 与活跃侧 result 同 id 并存）同属档案-记账分叉家族，但本例是「档案无终态行被补第二种口径」的新形态，既有条目（11-04#可改进#1 的在途判据建议）针对「误杀在飞」，不覆盖「给已死 run 补第二种终态」；本例无在飞误杀（run 早已死），损失仅统计口径失真。结论：量级极小的记账卫生缺口，适合随 run-resilience 车道下次交付顺带落地。
  - 建议：preflight 秒死路径落档案终态行（error 加 run_metrics），使档案与日志记账同源；启动清扫补写前对账日志侧已有 run_metrics 终态的 run（已有 error 记账即跳过补写或按记账终态对齐），消除「其他终态」口径吞掉真实失败的形态。

## 2026-12-12

### 浪费
- **停滞第26窗回落至33.3分钟，复核车道三run全部越线成新大头**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：本窗 5 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）1997.3 秒约 33.3 分钟纯墙钟等待，为廿六窗序列（…20.1→78.2→33.3）的回落窗；大头是自进化复核车道 3 个 run 停滞 1738.8 秒（29.0 分钟）占本窗合计 87%，且三 run 全部触发单 run 越线告警；零失败零金额损失，损失面全在墙钟。
  - 证据：数据摘要第 6 节车道级日汇总相加 code-fix 154.1s/1run + code-review 104.4s/1run + evolution 1738.8s/3run = 1997.3s；抽 4 个 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）核对吻合：evo-1796919515 stalls=8/合计 683.4s/max 117.0s、evo-1796926072 stalls=4/568.3s/max 225.7s、evo-1796928177 stalls=6/487.2s/max 98.3s、code-fix-1796921626 stalls=2/154.1s/max 85.4s；三条单 run 越线告警 60639725148f、bb98b739876f、775a6da6077b（run_stall_budget_warning，warning 级可见性信号）与三档案逐项吻合。
  - 调查评估：在自进化复核车道（蒸馏条目复核，本窗 3 个 run 复核 20 条、成本合计约 45.8 美元、模型均 glm-5.3-flash）暴露。已核实事实：合计按车道日汇总相加、抽 4 档案终态行逐项吻合；夜审 code-review-1796918618 停滞仅 1 次 104.4 秒、code-fix 台账修复批停滞 154.1 秒均远低于越线线。本窗新旁证是 evo-1796919515 停滞明细的请求体积从 88KB 单调膨胀至 2.3MB——停滞段与复核 run 上下文膨胀重合，为「长上下文」假说添旁证，但样本一窗不裁决单因（网关排队/长上下文/本地网络/provider 限流多假说并存口径不变，不预设）。三车道日累计均低于 30 分钟预算线（evolution 29.0 分钟逼近未破），零车道预算告警；窗内 provider 换道零出现（末次换道 12-09T18:11Z）。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 78.2 回升本窗 33.3，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作。结论：回落留痕零代码动作；复核车道停滞占比 87% 是本窗新形态（3 run 占墙钟 12.8%-31.3% 全部越线），留痕供后续对照。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若复核车道停滞占比仍超八成，按 run_metrics 的 model 字段出复核车道对照报告（本窗 3 run 均 glm-5.3-flash、字段齐备）；顺带人工清账本窗新增 3 条越线告警可并入既有告警出口条目一并处理。

### 失误
- （当日无）

### 可改进
- **单run停滞越线告警积压18条（15→18恶化），复核车道单窗新增3条**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：单 run API 停滞累计越线告警（run_stall_budget_warning，warning 级可见性信号：success 终态不豁免、纯留痕无处置动作）台账积压 18 条全部未处理，较上窗 15 条再增 3 条——本窗新增 3 条全部出自自进化复核车道（3 个复核 run 停滞 487-683 秒全部越线），出口缺口下越线判据每窗必然落新条、只进不出；承接出口方案滞留 pending 队列等人工接受。
  - 证据：admin_alerts.json（告警台账）实测 18 条该族告警全部 handled=False，新增 3 条为 60639725148f（evo-1796919515 停滞 683s 占墙钟 12.8%）、bb98b739876f（evo-1796926072 停滞 568s 占 31.3%）、775a6da6077b（evo-1796928177 停滞 487s 占 14.1%），与三 run 档案终态行逐项吻合；承接条目 4ff9d350d19d（run-stall-warning-consumption-exit，单 run 停滞告警消费出口方案，12-09 窗自进化复核立项）实测 status=pending。
  - 调查评估：在告警生命周期消费面暴露，重述 2026-12-11#可改进#2、2026-12-09#可改进#1（恶化：15→18 条）。已核实事实：18 条 handled 状态逐条读出、新增 3 条与档案终态行互证、承接条目 pending 状态核实。根因同前两窗：告警面无消费出口（无随 run 归档的自动过期、无按日聚合），越线判据每窗必然落新条；承接方案已立项但卡在接受闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户在设置页决定），接受批次停在 12-05（约 7 天零接受）。本窗新形态：复核车道单窗 3 run 全部越线——复核 run 墙钟 0.5-1.5 小时、8 个并行子代理回源使单轮请求体积膨胀至 MB 级，累计越线概率结构性偏高，该车道将成为越线告警的稳定产出源。与存量关系：承接 spec evo-add-run-stall-budget-warning 仍滞留 spec/changes/ 活跃区未归档（本窗复核）。结论：出口缺口确定性可修，量级随窗数线性增长，且新增产出源使增速可能加快。
  - 建议：①随自进化接受批次放行 4ff9d350d19d 落「对应 run 档案已归档即自动收口或按日聚合」出口，并顺带归档 evo-add-run-stall-budget-warning；②存量 18 条随出口落地一并出清，或先行人工批量清账（底层停滞窗口均已翻页）；③评估 300 秒累计线对复核车道的适配（按车道分档或提线），避免新产出源持续灌入。

- **蒸馏欠账docs-impact-declaration第8天major第6拍，12-18自动挂起倒计时6天**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：docs-impact-declaration（帮助文档影响声明 spec）的知识蒸馏（归档件提炼知识页的车道）欠账进入第 8 天（登记 2026-12-04），窗内第 5 拍、窗后第 6 拍 major 级催办告警全部无人处置，归档件知识页持续缺位；按终局出口的 14 天龄期挂起线推算，人工不动作将于 12-18 自动挂起止拍，此前还将空转约 6 拍。
  - 证据：告警 be6efc3a4a6c（knowledge_distill_retry_stale 蒸馏重试欠账催办，12-10T16:00Z，欠账 7 天）与 0d131406b89f（12-11T16:03Z，欠账 8 天，出窗 1 分钟在途）均 handled=False；.fenix/knowledge-distill-pending.json 实测 batches=[]（无待蒸馏批次——人工登记补蒸馏批次动作持续未发生）；终局出口两通道（core/knowledge.py 的 TRANSIENT_MISATTRIBUTION_CAUSES 瞬态词表双证据改判 + RETRY_SUSPEND_AFTER 14 天龄期挂起）按设计工作但该行两不沾。
  - 调查评估：在蒸馏车道消费面暴露，重述 2026-12-11#可改进#4、2026-12-09#可改进#2（恶化：第 7→8 天，催办 5→6 拍）。已核实事实如上（两拍告警、状态文件、pending 台账空）。本窗按承接复核更正一处历史证据：既往多窗引用的「同日 8 连成功」实为 6（evo-1796919515 复核 #5 自述；当日蒸馏档案已按 run 产物保留策略清理、无法独立回源，数字修正不改变方向——同日多次成功仍反证 12-04 的 unrecognized_model 拒识为瞬态）。根因同前窗：双证据改判需先有人登记 pending 批次（人工动作）、龄期挂起需等 12-18，机制闭环与事实修复之间的空转窗只能靠人工一次动作消解。与存量关系：终局出口（evo-distill-retry-ledger-terminal-exit，已合入入库）按设计工作。结论：人工一次登记即消解，12-18 自动挂起是兜底出口但仍有 6 天空转窗。
  - 建议：①人工登记一次 docs-impact-declaration 补蒸馏批次（归档件知识页补齐、催办止住、同时解锁改判通道）；或等 12-18 龄期挂起自然止拍；②机制小改（瞬态词表且登记日后同车道有成功蒸馏证据的 active 行提前转挂起）随蒸馏车道下次交付顺带落地。

- **main聚合推送通道缺位第四窗：IV批12提交滞留7~13小时靠todo顺带出清**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：本地 main 领先 origin/main 的 IV 交付批 12 个提交（12-11 10:40~17:10 落库的集成验证车道交付）滞留 7~13.4 小时未上远端，至 12-12 00:03 才随 todo 聚合提醒提交的写后推送被顺带带走——备份单点风险窗口约半个工作日；通道缺位本体第四窗持续（仍靠 todo 写后推送偶发顺带，无常规通道）。另按本窗复核更正上窗一处事实：上窗「60 提交滞留约 21 小时」不成立，该批已在写后 10 分钟被推送出清。
  - 证据：git log origin/main..main 实测 12 个 IV 提交滞留（最老 24390a3a9 12-11 10:40，最新 42b96effe 17:10）；origin/main reflog 显示 12-11 01:47 推送 6807708ef 后至 12-12 00:03 才再推送（e734f5305 update by push），IV 批随之出清、当前仅剩 2 个刚落的体检提交；上窗出清证据：git log origin/main 已含 12-11 01:00-01:47 全部台账修复批提交（c7144f7e9 merge 等）。
  - 调查评估：在 main 聚合提交推送面暴露，重述 2026-12-11#可改进#3、2026-12-09#可改进#3（持续），并按复核更正修正上窗事实陈述（evo-1796919515 复核 #4 自述「60 提交已于写后 10 分钟被夜窗推送出清」，git log origin/main 核实成立；按审计纪律不回改历史原文）。已核实事实如上。根因同前三窗：main 聚合提交无常规推送通道——spec 终态推送只在该 spec 终态流转时发生一次，todo 写后推送只覆盖 todo 相关提交且属偶发顺带（本窗 IV 批即被 00:03 todo 提交顺带带走），已终态 spec 的后续 merge 与框架自动提交（IV 交付、体检留痕）无触发面。与存量关系：承接条目 91b761057028（push 三连败静默放弃登记，dsh-plugins 仓同族亚型）与立项种子 add-push-rejection-classify-and-stall-alert 滞留 pending 队列（本窗复核仍 pending）。结论：系统性缺口第四窗，两窗点名的存量均被顺带推送出清说明「滞留-顺带出清」循环稳定存在，备份风险窗口约 7-21 小时，人工一次 push 即可即时出清。
  - 建议：①短期人工 git push 一次出清现存 2 个体检提交（防再次累积）；②随接受批次放行 add-push-rejection-classify-and-stall-alert，落「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」通道，并把 Fenix Harness 本仓「零尝试静默滞留」亚型纳入判据。

- **夜审全仓纯文本50.6%三连窗高位震荡，止损判据边缘且承接缺失**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：夜间全仓代码审查 run（code-review-1796918618，404 文件 2772 轮、成本 186.59 美元高于既往夜审 103-123 美元基线）纯文本轮（无工具调用的模型回复轮）1404/2772 占 50.6%，全仓形态三连窗高位震荡（55.1%→48.8%→50.6%），触发初筛双条件线（轮数>100 且占比>50%），每窗千轮级无工具调用轮的 token 空耗。
  - 证据：档案终态 run_metrics turns=2772/text_turns=1404/model=glm-5.3-flash（input_tokens=515 系父 run 编排层计量，轮数含子代理）；manifest（审查清单）实测 scope=full、404 文件、redispatch_of=None（全仓形态非续审）；全仓序列回源：12-06 窗 4.1%、12-08 窗 55.1%、12-09 窗 48.8%、本窗 50.6%；本窗交付面健康（404/404 全覆盖、33 条发现 minor 29/info 4、零 429、停滞仅 1 次 104.4 秒）。
  - 调查评估：在夜审全仓形态暴露，重述 2026-12-09#可改进#4（震荡持续）。已核实事实如上；夜审起跑时 daemon 为 12-09T22:27Z 启动的进程，晚于纪律节落地（11-27 提交），agents/code-review.md 纪律节在位——提示词未装载假说持续排除。止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降才转模型版本对照）处于边缘：12-06 窗 4.1% 是压降窗，其后 55.1/48.8/50.6 三窗连续高位无压降——按该判据转模型对照的条件已可论证达成。12-02 窗曾对照分档审查形态（4.0%/5.6% 低位），「纪律节对全仓父 run 编排形态结构性无效」假说继续获得旁证（同批装载同模型而两形态占比分化约 10 倍）。与存量关系：收敛试验承接种子 4e6e5ed0007d 已被保留清理删除，12-09 窗建议「随接受批次重建」未执行——模型对照通道至今无承接。结论：震荡三连窗高位，提示词层迭代已过止损边缘，下一步是模型对照但承接缺失。
  - 建议：①按止损判据对 code-review 全仓形态转模型版本对照处置（按 run_metrics 的 model 字段出对照报告），不再在提示词层继续迭代；②随接受批次重建收敛试验承接条目（原种子已被清理删除）；③对照报告同时覆盖分档审查形态（该形态持续 4-6% 低位，作为结构性无效假说的对照组）。

- **audit语义疑点52条零仲裁持续，disputed注记逐轮同步但人工欠账不动**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，知识真相源周期巡检）的 52 条语义疑点（contradiction 知识页互斥 50 条加 duplicate 2 条）零仲裁持续，仲裁登记文件至今不存在，escalated 27 条最老龄期 73 天（first_seen 2026-09-30）；体检对矛盾页的 disputed 注记正常逐轮同步但欠账本体不动，知识矛盾悬置持续。
  - 证据：findings 台账 .fenix/knowledge_audit_findings.json 实测 52 条（escalated 27/exempt 20/suspected 5）与前三窗逐字一致；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费的文件）实测不存在；todo.md 头部聚合提醒「27 条待人工仲裁（最长龄期 73 天）……已降频为每周一拍、欠账仍在」；12-12 00:03 体检落双提交（485975515 体检留痕 + e2d54db74 disputed 注记同步 10 页——对 10 个矛盾页头部的 disputed 注记追加新发现指纹，git show 核实）；env/verify 简写在 adjudication-choices-registry.md 源文件仍 1 处在位（行 65-70 一带守卫测试描述），按体检 upsert 语义（发现集变化整行替换、页内发现清零整行摘除）行在档即仍悬空。
  - 调查评估：在知识体检的人工消费面暴露，重述 2026-12-11#可改进#5、2026-12-09#可改进#5（持续，连续多窗零进展）。已核实事实如上。根因同前：仲裁只能由人工按指纹登记（框架仅负责聚合提醒、龄期计数与 disputed 页注记），用户侧持续未执行，属人工闭环缺失非框架缺陷；体检与提醒机制按设计工作（12-12 00:03 体检照常完成并同步注记）。与存量关系：12-11 窗建议「把 env/verify 等斜杠组合简写纳入锚点简写回退词表」经本窗复核更正——evo-1796919515 复核 #6 自述「落地机制非词表」，即简写引用回退（evo-knowledge-anchor-inline-shorthand-resolution）的实际落地机制不是词表扩容，该建议的具体落地路径需按既有交付的实现机制重核后再定。结论：语义仲裁零进展持续；env/verify 锚点行仍有效，消解路径待按更正后机制核实。
  - 建议：①人工一次性按 findings 台账 27 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（框架检查点自动消费后提醒即停）；②env/verify 简写的消解路径先核实 shorthand 交付的实际机制（按复核更正「非词表」），再决定是改知识页措辞还是扩判据。

- **env阻塞两面缺口连续第六窗未修，承接条目误引已更正为三条**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：fast-track 恢复重入消费陈旧验证报告（伪影阻塞累积）与回执校验竞态归因盲区两面连续第六窗未修；本窗零 env 阻塞事件零复发（窗内无 restart 高发窗事件、非防线生效），复发敞口为首次实测的 52 分钟烧 3 条 admin run 加 1 条 arbiter run 同型重演。
  - 证据：core/pm_engine/verification/fastlane.py 窗口内零改动、全文无「报告新鲜度校验」（grep 新鲜度/freshness 零命中）；core/admin_monitor.py:1757 env_fix_receipt_landed（env 修复回执落地校验器）判据无「复位被 fast-track 重入逆转」的竞态归因改判；承接更正：12-11 窗引用的 5acdd348d1f1 实为 code-fix-repair-discipline（12-06 修复兼容注释超实现）条目非 env 承接（items.jsonl 实测其标题与 spec 名），env 两面的真实承接为 pending 队列三条 4d1d79072d09（fix-fasttrack-reentry-stale-report）、6d204378abf0（fasttrack-freshness-gate-receipt-race-attribution）、76f604caf0e0（fix-receipt-race-blindzone）。
  - 调查评估：在 env 阻塞处置链暴露，重述 2026-12-09#可改进#6、2026-12-11#可改进#6（持续），并按本窗复核更正（evo-1796919515 复核 #7「承接条目误引重犯」）修正上窗证据：5acdd348d1f1 是 code-fix 修复纪律条目（12-05 窗批次），env 承接是三条其他条目——误引不改变「两面未修」的核心结论，但承接清单已按台账实测更正。已核实事实如上（两文件窗内改动面与判据逐段读出、三条承接条目台账核实）。根因同前：恢复重入通道对「report 生成时刻早于修复 commit 时刻」零防御；回执校验器对「testing 迁移后紧跟机器冻结逆转」迁移对不做竞态归因。与存量关系：两面不在已合回的 evo-add-adjudication-choice-coverage-and-stale-nudge 交付面，也不在 12-05 批次物化的 evo-add-freeze-inflight-repair-mutex、evo-fix-fastlane-reverify-repair-visibility 两 spec 范围（12-08 窗已核实）；三条承接种子全部滞留 pending 等接受。结论：确定性可修、承接在途，当前唯一卡点是接受闸门。
  - 建议：在 dashboard 设置页自进化页签接受 env 承接三条（4d1d79072d09、6d204378abf0、76f604caf0e0），落地「恢复重入前校验报告新鲜度改派 verifier 实跑」与「回执校验窗内竞态逆转对改判归因」两面；实施时注意与 12-05 批次已物化的两 spec（freeze-inflight-repair-mutex、fastlane-reverify-repair-visibility）的边界不重叠。

- **preflight秒死记账分叉同型第二例确诊（11-27 run），档案侧仍无终态行**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：派发前连通预检（lane_preflight，派发前对 provider host 做 DNS/连通探测的止损面）拦截秒死的 run 档案无终态行、被启动清扫补 interrupted，与日志侧 error 记账分叉的家族缺口第二例确诊——code-fix-1795811458（11-27 深链 DNS 解析失败拦截死亡）；单次损失极小（秒挂零成本零轮次）但 runs 统计把真实失败归入「其他终态」口径失真。
  - 证据：第二例档案 .fenix/runs/archive/code-fix-1795811458.jsonl 全文仅 3 行：provider_marker×2 + interrupted（reason=startup terminal-state sweep，daemon 启动时对尾部无终态 run 补写 interrupted 的扫描）；日志 11-27T20:30:58Z ERROR「code-fix 重试 run 失败…model-chain-unavailable…connectivity preflight failed (reason=dns_probe_failed, host=api.deepseek.com, getaddrinfo failed)」在证其 preflight 死因；第一例 code-fix-1796850681（12-09T21:11Z DNS probe timeout，档案 2 行同型）为 12-11 窗已核。
  - 调查评估：在 code-fix 派发前连通预检拦截路径暴露，重述 2026-12-11#可改进#7 并补第二例确诊（本窗 evo-1796919515 复核 #8 自述「同型确诊第 2 例」，我按日志与档案独立核实成立：11-27T20:30:58Z 的 ERROR 行与 3 行档案互证，两例共同形态是「日志侧有 error 记账、档案侧无终态行」）。已核实事实如上。根因同前窗：preflight 秒死路径只写日志侧 run_metrics 与 ERROR，不落档案终态事件行；启动清扫（liveness.py sweep_runs_without_terminal_state，判据只有「尾部无终态事件」）对「日志侧已有终态记账但档案无终态行」的 run 补写 interrupted，两侧口径各执一词。与存量关系：2026-11-06 窗蒸馏档案裂两份同属档案-记账分叉家族，但本家族是「给已死 run 补第二种终态」形态，既有条目（11-04 窗在途判据建议）针对「误杀在飞」不覆盖此形态；窗内零改动（本窗复核）。结论：量级极小的记账卫生缺口，家族两例证据齐备，确定性可修。
  - 建议：同 2026-12-11#可改进#7：preflight 秒死路径落档案终态行（error 加 run_metrics），使档案与日志记账同源；启动清扫补写前对账日志侧已有 run_metrics 终态的 run（已有 error 记账即跳过补写或按记账终态对齐）。

- **换道停滞计量漏报承接已立项（add-chain-failover-stall-carry-in）滞留pending**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：provider 候选环换道 run 的前段停滞不进任何告警面的缺口（11-28、12-09 两例实证，合计漏报约 58 分钟停滞）代码未修，但本窗自进化复核已立项承接 SPEC 草稿 add-chain-failover-stall-carry-in——缺口从无承接转为有承接待接受；换道复发时漏报面原样（本窗换道零出现，属 provider 平静非防线生效）。
  - 证据：承接条目 f0260904624f（换道计量漏报）实测 status=pending，spec 对象含完整四件套草稿（name=add-chain-failover-stall-carry-in、capability=cost-observability、标题「换道停滞并入终态计量恢复告警可见」，proposal 指向告警与记账三个消费面经 _read_terminal_run_metrics 按终态行取数的单源问题）；evo-1796919515 复核自述「worth_spec=true 1 条（f0260904624f 换道停滞计量漏报，已附四件套 SPEC 草稿）」；复核同时更正上窗表述：前段停滞数据未丢失（事件侧在档），只是告警与记账扫描面按终态行取数看不见。
  - 调查评估：重述 2026-12-11#可改进#1（进展：承接已立项）。已核实事实如上（条目台账、草稿内容、复核自述三源互证）。上窗条目「换道时计量段重置、前段停滞丢失」的表述经复核更正为「前段停滞未丢失仅扫描面失明」——事件侧停滞数据完整（数据摘要 api-stall 聚合行即事件侧口径），缺口收窄为消费面取数单源问题，修复面相应更小（并段聚合或对账兜底即可，无需改计量采集）。本窗换道零出现（末次换道 12-09T18:11Z），漏报未复发属 provider 平静。与存量关系：条目 status=pending 等接受闸门，接受后走正常流水线；与越线告警出口条目同属告警可见性家族但触发面不同不重复。结论：承接在途，落地前敞口原样。
  - 建议：随自进化接受批次放行 f0260904624f 物化 add-chain-failover-stall-carry-in；实施时按复核更正后的口径收窄范围（消费面并段/对账，不动采集面）。

- **散件尾账2条持续挂账，主树问题本体已净、现存WIP为IV会话在飞**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：主树散件（untracked/tracked 未提交滞留）链上 2 条告警尾账持续挂账：61c396a5d7e6（12-06 主树 untracked 散件超阈值滞留 info 留痕）与 35b4f956cf8d（12-08 maintree_stray_wip_stale 处置中标记 major）——两者描述的问题本体均已解，告警继续挂超期提醒面；主树现存 11 个未提交文件为 IV 交互会话在飞 WIP（7 modified + 4 untracked，集成验证技能与测试），属正常工作态非散件。
  - 证据：admin_alerts.json 实测两条 handled=False；core/dashboard/routes/base.py（35b4f956cf8d 描述的散件之一）git status 零输出（已净）；当前主树 git status 的 11 个文件与 12-11 窗 IV 交付工作对应（IntegrationVerifyModal、annotator.js、fenix-ui-debug SKILL 等）；本窗散件类零新增告警（处置链零触发）。
  - 调查评估：重述 2026-12-09#可改进#7（持续；12-11 窗已更正该条目的「3 条」为 2 条——2 条处置中标记实测 12-07 已联动收口）。已核实事实如上。根因同前：告警生命周期联动已覆盖源 signal 回写（12-07T17:58 处置收尾联动实证）与 disposition 标记的部分形态，但 info 留痕类无终局出口、跨形态标记的收口不完整。与存量关系：与归档 spec 冻结告警条目同属「告警生命周期与终态无联动」家族；本窗零新触发、纯尾账。结论：量级小、人工一次清账即可出清；当前 11 个 WIP 文件是 IV 交互会话在飞，若滞留超宽限期会触发新一轮散件升级属正常机制，随会话收尾提交自然收敛。
  - 建议：人工按先例清账 2 条（61c396a5d7e6 注记散件已收编、35b4f956cf8d 注记 tracked 散件已净）；机制面（info 留痕终局出口、标记收口补全）随「告警生命周期联动」家族既有种子一并落地。

- **自进化接受闸门空转约7天，pending 17条五个机制承接被同一卡点阻塞**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 7 天无接受批次（最近批次 12-05T01:44），pending 队列 17 条（上窗 15→17，新增换道计量承接 f0260904624f 与 writeoff 快照核销 73545eac675e）、最老登记 12-05T16:57Z 约 6 天，越线告警出口、main 推送、换道计量、env 两面四个机制缺口的承接种子全部滞留同一队列，缺口修复整体被同一卡点阻塞。
  - 证据：.fenix/evolution/items.jsonl（自进化条目台账）实测 pending 恰 17 条、drafts 目录 17 个、最老 created_at=2026-12-05T16:57Z；队列中的机制承接：4ff9d350d19d（越线告警消费出口）、91b761057028（push 断链分类与滞留告警）、f0260904624f（换道停滞并段）、6d204378abf0/4d1d79072d09/76f604caf0e0（env 阻塞两面三承接）；本窗复核产出 f0260904624f 立项即入队滞留。
  - 调查评估：重述既往多窗的接受闸门条目（持续，队列 15→17 温和增长）。已核实事实如上。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障。与存量关系：本窗多个条目（越线告警 I1、main 推送 I3、换道计量 I8、env 两面 I6）的共同卡点都落在同一接受动作上——一次批量接受可同时解锁五条机制线；12-02 窗曾建议打开 self_evolution.auto_accept 根除排队，未采纳。结论：队列温和增长、机制线积压，人工一次批量裁决即大头出清。
  - 建议：在 dashboard 设置页自进化页签对 17 条 pending 批量裁决（优先放行 4ff9d350d19d、91b761057028、f0260904624f 与 env 三条机制种子），或打开 self_evolution.auto_accept 根除排队；已被后续工作兑现或证伪的条目裁决时直接拒绝以免空转立项。

## 2026-12-13

### 浪费
- **停滞第27窗回落至27.4分钟，三run全部越单run越线**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 3 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）1645.5 秒约 27.4 分钟纯墙钟等待，为廿七窗序列（…20.1→78.2→33.3→27.4）连续第二窗回落；三个停滞 run 全部越过单 run 300 秒累计线各落一条 warning；零失败零金额损失，损失面全在墙钟。
  - 证据：数据摘要第 6 节车道级日汇总三行相加 548.2+777.2+320.1=1645.5 秒；三个 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）逐项吻合：code-review-1797004972（夜间全仓代码审查 run，405 文件 1741 轮 2.12 小时）stalls=8/合计 777.2s/max 145.7s、code-fix-1797012615（code-review 台账修复 run，30 条条目 fixed 28/skipped 2、定向 pytest 896 全绿）stalls=7/548.2s/max 94.6s、evo-1797012521（自进化复核 run，复核 14 条产出 4 个 SPEC 草稿）stalls=2/320.1s/max 232.8s；对应三条 run_stall_budget_warning（单 run 停滞累计越线告警）落账全部未处理。全窗最长单轮 232.8 秒低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）零出现；三车道日累计均低于 30 分钟预算线、零车道预算告警；provider 换道零出现（daemon 日志末次换道停在 12-09T18:11Z）。窗内唯一一次重启为 03:54 计划内陈旧自愈，排水 0 秒零在飞被杀；「在跑/无终态 1」经核实为窗界处新起的夜审 run code-review-1797091239 正常起点、非滞留残留。
  - 调查评估：在夜间审查、台账修复批与自进化复核三车道暴露。已核实事实：合计按车道日汇总相加重算、三 run 档案终态行逐项吻合；零换道使终态行未发生计量分段（换道漏报缺口本窗无复发面，两源口径一致）。两个离群信号判读：code-fix-1797012615 时长 3158.7s 为组中位 967.1s 的 3.3 倍，实为 30 条大批量修复加定向回归的合法工作时长（停滞仅占墙钟 17.4%），非浪费；code-fix-1797016466 收尾自述首波 8 路并发中 2 组子代理死于 429 后按记忆降档转串行重派完成——daemon 日志窗内 error_status=429 零命中（死亡发生在 run 内部子代理层），429 三层节流（code-review-lane 域入库能力）按设计救回。停滞根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：33.3→27.4 连续回落，条件不成立。与存量关系：检测/记账/车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作。结论：回落留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升即按 run_metrics 的 model 字段出停滞-模型对照报告；本窗 3 条新增越线告警随消费出口落地一并出清（见可改进条目）。

### 失误
- （当日无）

### 可改进
- **越线告警积压21条（18→21恶化），消费出口承接滞留**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：单 run API 停滞累计越线告警（run_stall_budget_warning，warning 级可见性信号：success 终态不豁免、纯留痕无处置动作）台账积压 21 条全部未处理，较上窗 18 条再增 3 条——本窗新增 3 条恰为三个停滞 run，越线判据每窗必然落新条、只进不出，复核车道与夜审已成稳定产出源。
  - 证据：告警台账实测 21 条该族全部 handled=False：新增 25cd341997db（code-review-1797004972 停滞 777s）、4ef49825280e（evo-1797012521 停滞 320s）、ef5d53e18189（code-fix-1797012615 停滞 548s），与三 run 档案终态行逐项吻合；存量最早一批 12-06T14:36 同秒批量 7 条已挂约 7 天。本窗 admin 处置 run 唤起时附载 5 条 24h 超龄催办核查（处置记录描述载「同轮附载 5 条 run_stall_budget_warning」），附载提醒是该族当前唯一消费面。承接条目 4ff9d350d19d（run-stall-warning-consumption-exit，单 run 停滞告警消费出口方案）实测 status=pending；spec/changes/evo-add-run-stall-budget-warning（越线告警本体交付件）tasks 4/4 全勾仍滞留活跃区未归档。
  - 调查评估：在告警生命周期消费面暴露，重述 2026-12-12#可改进#1、2026-12-11#可改进#2（恶化 18→21）。已核实事实如上。根因同前两窗：越线告警按入库设计为可见性纯留痕（cost-observability 域 api-stall-observability 能力页现行口径「可见性纯留痕与升级档受控重派显式划界」），无随 run 归档的自动过期、无按日聚合；出口方案已立项但卡在接受闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户在设置页决定），最近接受批次停在 12-05（约 8 天）。与存量关系：evo-alert-disposition-closure-linkage（12-05 批次物化并实现）交付的是 disposition 类闭合通路，不含本族 signal 类自动出口，边界互补不重复。结论：出口缺口确定性可修，量级随窗数线性增长。
  - 建议：在 dashboard 设置页自进化页签接受 4ff9d350d19d，落「对应 run 档案已归档即自动收口或按日聚合」出口并顺带归档 evo-add-run-stall-budget-warning；存量 21 条随出口落地出清，或先行人工批量清账（底层停滞窗口均已翻页）。

- **散件收编choice双执行残留：run直写后框架重执行失败留尾账**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：本窗散件 WIP（主树未提交改动滞留）处置链完成一次正确收编，但暴露双执行缝隙：处置 run 自己直写主树提交后 26 秒，框架侧统一执行器再机械执行同一 choice 撞上已空清单落 1 条 ERROR 与 1 条 pending 失败记录，散件链尾账从 2 条增至 3 条；实损极小（一次空转执行加 3 条人工清账），机制面零缺陷。
  - 证据：事件链（UTC，run 档案 admin-fenix-harness-1797012069.jsonl 与 daemon 日志逐行核实）：处置 run 两预检通过后于 18:07:51 直写主树提交 105c2b93c（11 文件=信号清单 7 个 tracked 加 4 个配套测试/知识注记，+995/-209）→ 18:08:06 run 覆写最终处置记录（result=resolved、choice_id=commit_stray_wip、回填提交 hash）→ 18:08:17.678 框架经统一执行器 admin_choice_exec（裁决 choice 统一执行器，admin_monitor.py:12268 单源引用）机械执行 commit_stray_wip 失败：「信号清单内文件已全部不在当刻工作区改动中……不产生空提交」→ 源信号 18d72013197c 由认领核销（指纹文件集全部入库且集合 clean 时自动核销）于 18:08:35.422 收口；残余 c675bf11d57c（失败 choice 处置记录）handled=False，加存量 61c396a5d7e6（12-06 主树 untracked 散件 info 留痕，自述「不派生任何自动处置、仅留痕」）与 35b4f956cf8d（12-08 maintree_stray_wip_stale 处置记录）共 3 条 pending；当前主树 git status 干净。
  - 调查评估：在 maintree_stray_wip_stale（主树 tracked 散件滞留盘点信号）升级处置链收尾时暴露，重述 2026-12-12#可改进#9（恶化：2→3 条，新增失败 choice 子形态）。已核实事实：提交内容、run 内直写动作、ERROR 原文、认领核销日志、三条 handled 状态逐一度核。根因分层：choice 执行器行为完全符合入库规则（admin-ops 域 adjudication-actions 能力页明文「交集为空返回明确 error、不产生空提交」，陈旧清单静默跳过），认领核销 18 秒后自动收口源信号——机制面全部按设计工作；缝隙在「run 已用直写 git 提交达成 choice 语义（处置记录附提交 hash），框架收尾仍机械重执行同一 choice」，重执行撞上必空清单必然失败，失败记录按 scope-guard（裁决 choice 作用域守卫）「失败记 failed 保留待重审」设计滞留。与存量关系：认领核销扩面（evo-stray-escalation-claim-closeout、evo-stray-wip-escalation-claim-closeout，12-05 批次实现）已覆盖 signal/escalation 条目收口，本形态（执行前置对账）不在其交付面。结论：一次批量清账即出清，机制小改明确可起草。
  - 建议：闭环出口 choice 执行前先做结果对账：信号清单文件集已全部入库且工作区 clean（复用认领核销同款机械判据）即跳过执行并注记「已由处置动作达成」收口记录，替代 failed 滞留；短期人工按先例批量清账 3 条（resolve_note 注记指向提交 105c2b93c）。

- **audit疑点52条零仲裁持续，锚点悬空半边经体检出清**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：知识体检（knowledge audit，对知识真相源规则冲突与过期项的周期巡检）的 52 条语义疑点（contradiction 知识页互斥 50 条加 duplicate 2 条）零仲裁持续，仲裁登记文件至今不存在，escalated 27 条最老龄期达 74 天（first_seen 2026-09-30）；锚点悬空半边（知识页代码锚点指向不存在路径）本窗确认出清——台账已零 anchor 类条目、todo 登记行全部摘除，欠账从双线收敛为语义仲裁单线。
  - 证据：findings 台账 .fenix/knowledge_audit_findings.json（12-13 00:03 最新一轮体检重写）实测 52 条：escalated 27/suspected 5/exempt 20，kind 分布仅 contradiction 50 加 duplicate 2、anchor 类零条，全库检索 env/verify 零命中；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）实测不存在；todo.md 头部聚合提醒「27 条待人工仲裁（最长龄期 73 天）……已降频为每周一拍、欠账仍在」（周拍口径）；体检日志 spec/knowledge/log.md 12-11/12-12/12-13 三轮逐字「修 0 / 转写 0 / 待人工 52 / 过 7」；todo 现文 grep「锚点悬空」零命中。
  - 调查评估：在知识体检的人工消费面暴露，重述 2026-12-12#可改进#5、2026-12-11#可改进#5（语义半边持续；锚点半边出清）。已核实事实：findings 计数与种类、仲裁文件存在性、体检日志序列、todo 行摘除逐一度核；按体检登记 upsert 语义（发现集变化整行替换、页内发现清零整行摘除），最新两轮体检照常运行且不再发现锚点悬空，出清事实由台账与日志双源确认。出清动作归属未核实（简写引用回退判据收敛、知识页措辞自然不命中或目录级放行，多假说并存不裁决）。与存量关系：体检误报判据缺口已有自进化承接条目 623966fcbc80（audit 待人工输出精度缺口，本窗新增 pending）排队待接受，不重复立项。结论：锚点欠账大头出清，语义仲裁是剩余主欠账，人工一次登记即停。
  - 建议：人工一次性按 findings 台账 27 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架检查点自动消费后提醒即停；env/verify 出清的具体生效机制可顺带核实留痕（归属多假说不裁决）。

- **env阻塞两面第七窗未修，零复发属平静**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：fast-track 恢复重入消费陈旧验证报告（伪影阻塞累积）与回执校验竞态归因盲区两面连续第七窗未修；本窗零 env 阻塞事件零复发（窗内无 verify_env_blocked 类信号、非防线生效），复发敞口为首次实测的 52 分钟烧 3 条 admin run 加 1 条 arbiter run 同型重演。
  - 证据：core/pm_engine/verification/fastlane.py 实测无「报告新鲜度校验」逻辑（grep 新鲜度/freshness/report_mtime 零命中）；core/admin_monitor.py:1757 env_fix_receipt_landed（env 修复回执落地校验器）判据无「复位被 fast-track 重入逆转」的竞态归因改判；窗内 core/ 提交全部为 code-review 台账修复（e83cc6fd4 品牌登记 pop 键归一化、0a3857841 liveness 判 JSON 解析异常面拓宽等），均不触及两面；承接条目 4d1d79072d09、6d204378abf0、76f604caf0e0 实测 status=pending。
  - 调查评估：重述 2026-12-12#可改进#6、2026-12-11#可改进#6（持续，第六→第七窗）。已核实事实如上。根因同前：恢复重入通道对「report 生成时刻早于修复 commit 时刻」零防御；回执校验器对「testing 迁移后紧跟机器冻结写点的逆转迁移对」不做竞态归因。与存量关系：两面不在 12-05 批次物化的 evo-fix-fastlane-reverify-repair-visibility 交付面（本窗复核其 proposal：范围为受理重验执行根含修复与空转止损），也不在 evo-add-freeze-inflight-repair-mutex 范围；唯一承接是 pending 三条。结论：确定性可修、承接在途，卡点在接受闸门。
  - 建议：在 dashboard 设置页自进化页签接受 env 承接三条（4d1d79072d09、6d204378abf0、76f604caf0e0），落地「恢复重入前校验报告新鲜度改派 verifier 实跑」与「回执校验窗内竞态逆转对改判归因」两面。

- **preflight秒死记账分叉第三窗零新例，档案终态行缺口未修**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：派发前连通预检（lane_preflight，派发前对 provider host 做 DNS/连通探测的止损面）拦截秒死的 run 档案无终态行、被启动清扫补 interrupted、与日志侧 error 记账分叉的家族缺口（已确诊 2 例：12-09 与 11-27 run）连续第三窗未修；本窗零预检拦截零新例（全窗唯一 ERROR 为散件 choice 双执行失败），runs 统计口径失真敞口原样。
  - 证据：窗内 ERROR 总数 1（数据摘要第 4 节，即散件 choice 双执行失败），无 preflight 类 ERROR；runner.py 窗内唯一提交 e83cc6fd4 为品牌登记 pop 键归一化（code-review 台账条目 f7823d22d402，8 行改动），不触及 preflight 档案落行；liveness.py 唯一提交 0a3857841 为 verdict JSON 解析异常面拓宽（RecursionError 补接，6 行改动），不触及清扫对账。
  - 调查评估：重述 2026-12-12#可改进#7、2026-12-11#可改进#7（持续，零新例）。已核实事实如上。根因同前两窗：preflight 秒死路径只写日志侧 run_metrics 与 ERROR、不落档案终态事件行；启动清扫（daemon 启动时对尾部无终态 run 档案补写 interrupted 的扫描，判据仅「尾部无终态事件」）对日志侧已有记账的 run 补写第二种终态，两侧口径分叉、真实失败被归入「其他终态」。与存量关系：run-resilience 域启动清扫「孤儿进程存活不阻塞补写」为入库设计，本缺口是其对「已死 run 的第二种终态」形态的边界空档。结论：量级极小的记账卫生缺口，确定性可修，适合随 run-resilience 车道下次交付顺带落地。
  - 建议：preflight 秒死路径补落档案终态行（error 加 run_metrics），使档案与日志记账同源；启动清扫补写前对账日志侧已有 run_metrics 终态的 run（已有 error 记账即跳过补写或按记账终态对齐）。

- **main聚合推送缺位第五窗：38提交批滞留16-18小时**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：本窗 02:07-03:49 落库的 code-review 台账修复批（约 38 个提交，含 34 个修复与散件收编、2 个 merge）滞留本地约 16.4-18.1 小时未上远端，直到 20:13 一个无关提交落库后 12 秒的推送才顺带全数带走——这批交付为单机孤本，备份缺失风险窗口约大半个工作日；通道缺位本体第五窗持续，仍靠 todo 写后推送等偶发通道顺带覆盖。
  - 证据：origin/main reflog 显示 12-12 00:03:37/00:11:06/00:42:00/00:43:39 四次推送（均为 todo/自省/标记类提交即时推送）后，下一次推送停在 20:14:01（d81cd3e9e 于 20:13:49 提交后 12 秒「update by push」），中间约 16.5 小时零推进；批内最老提交 105c2b93c（02:07:51）、最新 merge 524c1660a（03:49）；当前 git rev-list --count origin/main..main 实测 0（存量已出清）；窗内 daemon 日志零本仓推送尝试记录。承接条目 91b761057028（push 三连败静默放弃登记，dsh-plugins 仓同族亚型）实测仍 pending。
  - 调查评估：在 main 聚合提交推送面暴露，重述 2026-12-12#可改进#3、2026-12-11#可改进#3（持续：第四→第五窗）。已核实事实：reflog 推送序列、批内提交时间跨度、当前领先数逐一度核。根因同前四窗：main 聚合提交无常规推送通道——todo 写后推送只覆盖 todo 相关提交（00:03-00:43 框架提交均即时推走即旁证），已终态 spec 的后续 merge 与框架自动提交（台账修复批、散件收编）无触发面，「滞留-顺带出清」循环稳定存在。与存量关系：12-05 窗复核曾裁「现势已自愈」，被 12-11 窗 60 提交与本次 16-18 小时滞留连续推翻（顺带推送属偶发非修复）。结论：功能零损失、备份单点风险随滞留时长线性累积，机制承接唯一出口在接受闸门。
  - 建议：随接受批次放行 91b761057028 对应的 add-push-rejection-classify-and-stall-alert 方向，落「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」通道，并把 Fenix Harness 本仓「零尝试静默滞留」亚型纳入判据；存量当前为 0 无需人工补推。

- **接受闸门空转8天pending涨至21条，六条机制承接同卡点**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 8 天无接受批次，pending 队列从 17 条涨至 21 条、草稿目录同步 21 个；越线告警出口、main 推送、换道计量、env 两面共六条机制承接全部滞留同一队列，缺口修复整体被同一人工卡点阻塞，且窗内复核仍在净产 4 条新 pending，队列反向增长。
  - 证据：.fenix/evolution/items.jsonl（自进化条目台账）实测 pending 恰 21 条、drafts 目录 21 个、最老 4d1d79072d09 登记 2026-12-05T16:57Z（约 7.3 天）；台账已无任何含 decided_at 的条目（既往接受批次条目随保留清理出清，末次批次时刻不可从台账直读）；spec/changes/ 目录最晚物化时点 12-05（本窗零新物化，旁证接受停摆）；窗内 evo-1797012521（自进化复核 run）复核 14 条产出 4 条新 pending：12b0ab2025aa（评审修复循环 8 晚累计 $49.69）、35f2b003ac10（code-review 车道停滞越线）、623966fcbc80（audit 输出精度缺口）、d2f96a376fd3（SPEC 锁伴生文件泄漏第 7 天）。
  - 调查评估：重述 2026-12-12#可改进#10（恶化：17→21 条，队列首条龄期约 6.4→7.3 天），并覆盖 12-11#可改进#2 等多窗条目的共同卡点。已核实事实如上。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；窗内复核管线工作正常（evo-1797005871 复核 11 条全部 worth_spec=false 不立项、evo-1797012521 产出 4 条 worth_spec=true 附四件套草稿），仅人工出口停摆。与存量关系：六条机制承接（4ff9d350d19d、91b761057028、f0260904624f、4d1d79072d09、6d204378abf0、76f604caf0e0）分别对应本窗可改进各条目的唯一落地路径，一次批量裁决可同时解锁。结论：队列反向增长证明纯提醒无法收敛，人工一次批量裁决即大头出清。
  - 建议：在 dashboard 设置页自进化页签对 21 条 pending 批量裁决（优先放行上述六条机制承接），或打开 self_evolution.auto_accept 根除排队；已被后续工作兑现或证伪的条目裁决时直接拒绝以免空转立项。

- **换道停滞计量漏报零复发，承接条目滞留pending**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：provider 候选环换道 run 的前段停滞不进任何告警面的计量缺口（11-28、12-09 两例实证，合计漏报约 58 分钟停滞）本窗零复发——窗内 provider 换道零出现，属 provider 平静非防线生效；承接条目滞留 pending 待接受，对应 SPEC 尚未物化。
  - 证据：daemon 日志全量检索 provider switched 零窗内命中（末次换道 12-09T18:11:06Z）；夜审 run code-review-1797004972 终态行 latency_stall_total_seconds=777.179 与事件侧车道日汇总 777.2s 两源一致（未换道 run 无计量分段，缺口无复发面）；条目 f0260904624f（换道停滞并段，12-10 窗自进化复核立项、附四件套 SPEC 草稿）实测 status=pending；spec/changes/ 无 add-chain-failover-stall-carry-in 目录。
  - 调查评估：重述 2026-12-12#可改进#8、2026-12-11#可改进#1（持续，零复发）。已核实事实如上。与存量关系：缺口本体在消费面取数单源（换道时计量段重置、终态行只含末段指标而告警扫描面按终态行取数），修复面按复核更正口径收窄为「消费面并段/对账，不动采集面」；唯一承接卡在接受闸门。结论：落地前敞口随每次换道复发，本窗平静留痕。
  - 建议：随自进化接受批次放行 f0260904624f 物化 add-chain-failover-stall-carry-in（按复核更正口径收窄范围为消费面并段/对账）；下窗若再现换道即按既有两例口径核对告警面漏报。

- **夜审纯文本回落41.8%跌破处置线，admin车道首窗命中51.4%**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗双向：夜审全仓形态回落至 41.8%，跌破 45% 处置观察线并打断三连窗高位震荡；admin 车道 51.4% 首窗命中——该车道自 11-12 窗后首次命中，且不在任何输出纪律节覆盖面内。
  - 证据：code-review-1797004972（夜间全仓审查 run，结果行 405 files reviewed、redispatch_of=None 全仓形态）终态 run_metrics turns=1741/text_turns=728/model=glm-5.3-flash；全仓序列回源：12-06 窗 4.1%→12-08 窗 55.1%→12-09 窗 48.8%→12-12 窗 50.6%→本窗 41.8%；admin-fenix-harness-1797012069（散件收编处置 run，427.7 秒 111 轮成功收尾、六轮归因核实后直写提交）text_turns=57/111（51.4%）过初筛双条件线；agents/ 模板实测：planner-plan/code-review/code-fix 三模板均有「输出纪律（逐轮叙述性输出约束）」节，agents/administrator.md 无该节（grep 零命中）。
  - 调查评估：观察条目（2026-11-27#输出纪律观察#1 起）第八窗回访。已核实事实：两组占比、model 字段、模板覆盖面逐一度核。归因注意：本窗 405 文件与历史命中窗 385-404 文件同型，「场景结构差异」假说弱化，但一窗回落不足以判纪律节生效（该序列历史高低震荡，12-12 窗曾论证三连窗高位使止损判据（连续 3 轮观察窗占比无压降转模型对照，planner-plan-output-discipline 能力页口径）达成边缘——本窗 41.8% 回落使无压降计数归零，处置条件不成立）。admin 车道命中属未覆盖面：该 run 111 轮中 57 轮纯文本伴随处置叙述与结论成文，是否属可收敛叙述未定。与存量关系：admin 车道无纪律节、无承接条目，按现行规则「同车道连续两窗命中才做收敛试验」本窗为首窗留痕。结论：双向观察留痕，零代码动作。
  - 建议：夜审维持按止损判据观察（下窗再现 ≥45% 且连续即评估按 model 字段做模型版本对照）；admin 车道留痕首窗，若下窗再命中构成连窗，比照 planner-plan/code-review/code-fix 三模板既有做法评估为 administrator 模板补输出纪律节或做模型对照。

## 2026-12-14

### 知识真相源
- audit 待人工发现：spec/knowledge/domains/admin-ops/adjudication-choices-registry.md：锚点悬空: env/verify

### 可改进
- **[arbiter:add-payl] arbiter-alert-sidecar-summary-truncation**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：裁决包五段叙事的处置时间线/证据回链段对人工读侧不可见，调查可核查性降级；决策所需核心理由仍在 recommended_action 字段（全文），危害有限。
  - 证据：admin_alerts.json 告警 237ed9a7a03e 的 arbiter_upgrade.summary 恰为 2000 字符且在句中截断（止于「…评审结」）；完整 arbiter 报告文件无落盘保留（.fenix/ 下无历史 arbiter_report-* 文件，run 归档仅存转录 jsonl）。；触发 run_id=arbiter-add-payload-authoring-and-verify-wip-isolation-1797261941（签名 add-payload-authoring-and-verify-wip-isolation::spec-review-rejected，来源 startup）
  - 调查评估：触发信号 spec-review-rejected（spec=add-payload-authoring-and-verify-wip-isolation）：'add-payload-authoring-and-verify-wip-isolation' 方案连续 2 次被评审否决（已自动复评 1 次仍不成立），需人工修订方案或撤销（blocking findings: G1 核心前提「载荷作者缺位、自动通道对 requires_payload 一律前置跳过、策略写死转人工」在 HEAD 不成立。core/admin_auto_exec.py:590-608 的载荷门已改为调用 _draft_choice_payload（同文件 :778-828），从 .fenix/verify-progress/<spec>/test_scenarios.jso。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：侧车摘要截断改结构化压缩（保留五段标题与要点，截断处附完整报告归档路径回链），或将完整 arbiter 报告随告警归档留存供读侧两源合并渲染。

- **[arbiter:add-payl] backlog-sweep-chain-endpoint-redispatch**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：每次 daemon 重启都会对同一「已升级人工等待裁决、现场未变化」的冻结+告警件重复派发 Arbiter，按配额上限最多额外消耗 2 次完整调查预算（本次前序 run 55s/约 1.39 USD + 本次重复 run）并产生重复 escalation 台账与告警 narrative 抖动；人工队列中的件因此被反复翻查而无新增决策信息。
  - 证据：daemon 启动存量回扫在 2026-12-14T10:43:23Z 对告警 `237ed9a7a03e`（已处于 chain.endpoint_kind=arbiter-escalated 的人工队列、前序 Arbiter run 1797240869 已于 09:35:24Z 产完整 escalate 裁决包并记 ledger `arb-ledger-1797240924348-9395`、现场无任何变化）再次入队派发 Arbiter run 1797245003（`.fenix/logs/fenix-harness.log:16480-16481`：`arbiter 触发入队 ... alert=237ed9a7a03e source=startup` / `arbiter 存量回扫完成 source=startup 候选=1 派发=1`）。`core/pm_engine/arbiter.py:878-980` 的 `_backlog_candidates` 仅排除 dead-man 与配额已耗尽的签名（`arbiter_rulings=1 < 3` 不排除），`escalation_chain.py` 的链终点防自环只覆盖事件咽喉 `submit_for_alert` 与链上下文入口，启动回扫经 `submit_trigger` 直调绕开该守卫。；触发 run_id=arbiter-add-payload-authoring-and-verify-wip-isolation-1797245003（签名 add-payload-authoring-and-verify-wip-isolation::spec-review-rejected，来源 startup）
  - 调查评估：触发信号 spec-review-rejected（spec=add-payload-authoring-and-verify-wip-isolation）：'add-payload-authoring-and-verify-wip-isolation' 方案连续 2 次被评审否决（已自动复评 1 次仍不成立），需人工修订方案或撤销（blocking findings: G1 核心前提「载荷作者缺位、自动通道对 requires_payload 一律前置跳过、策略写死转人工」在 HEAD 不成立。core/admin_auto_exec.py:590-608 的载荷门已改为调用 _draft_choice_payload（同文件 :778-828），从 .fenix/verify-progress/<spec>/test_scenarios.jso。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：在 `_backlog_candidates` 增加排除条件：同 spec 的 pending 告警 chain 上下文 `endpoint_kind == arbiter-escalated`（或该签名已存在 chain-escalated/escaped 台账且自那以后 spec/告警未发生变化）时不再作为回扫候选；或将 `submit_for_alert` 的链终点防自环守卫下沉到 `submit_trigger` / 回扫路径（按 trigger 伴生 chain 标记或告警 chain 字段判定），仅保留对「冻结后从未成功拍板」件的回扫兜底。

- **[arbiter:add-payl] frozen-dispatch-race**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：每次冻结事件可能仍派发并短暂运行 Admin（消耗 token/轮次并产生 failed disposition 噪声），与零派发零消耗契约不符。
  - 证据：日志 .fenix/logs/fenix-harness.log 2026-12-14T09:34:29.066Z 记录 spec 冻结转人工后，daemon 于 09:34:29.5 仍 spawn admin run admin-add-payload-authoring-and-verify-wip-isolation-1797240868（provider_marker chain_index=1/chain_len=2），其执行 3 turns 消耗 108,885 input tokens（run_metrics）后才在 09:34:30.130Z 被 frozen-terminated；对照设计语义「frozen 预检让位：Admin 车道冻结态不派发（0 尝试 0 消耗）」存在竞态缺口。；触发 run_id=arbiter-add-payload-authoring-and-verify-wip-isolation-1797240869（签名 add-payload-authoring-and-verify-wip-isolation::spec-review-rejected，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 spec-review-rejected（spec=add-payload-authoring-and-verify-wip-isolation）：'add-payload-authoring-and-verify-wip-isolation' 方案连续 2 次被评审否决（已自动复评 1 次仍不成立），需人工修订方案或撤销（blocking findings: G1 核心前提「载荷作者缺位、自动通道对 requires_payload 一律前置跳过、策略写死转人工」在 HEAD 不成立。core/admin_auto_exec.py:590-608 的载荷门已改为调用 _draft_choice_payload（同文件 :778-828），从 .fenix/verify-progress/<spec>/test_scenarios.jso。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：在 admin spawn 前做带锁二次 frozen 复核（与 freeze_for_human 串行化），或将 frozen 检查前移至队列出队/worker 启动瞬间并在已冻结时直接以 yielded_to_arbiter 收口而不启动进程。

- **[arbiter:add-payl] orphan-spec-staleness-precheck**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：陈旧孤儿草案自动复活进入评审与处置链，空耗 2 轮评审预算（两轮合计约 2.4 USD、40+ 万 cache token）并产生无信息量的人工升级；滞留时间越长前提被后续实现推翻的概率越高。
  - 证据：spec `add-payload-authoring-and-verify-wip-isolation` 于 f74f5f7b6（2026-11-12）提交后因注册写错主树根 STATE.md 而孤儿 32 天；期间 988f0e9dd（2026-12-06）等提交已落地其大部分目标能力。2026-12-14 admin run 1797240237 仅做 lint 即注册并自动晋升 reviewing，未核对草案时效与既有实现覆盖，随后两轮 spec-review（8010e6-1797240700、7321ed-1797240839）均 substantive 驳回并冻结，触发 Arbiter。；触发 run_id=arbiter-add-payload-authoring-and-verify-wip-isolation-1797240869（签名 add-payload-authoring-and-verify-wip-isolation::spec-review-rejected，来源 chain-handoff:escalation-alert）
  - 调查评估：触发信号 spec-review-rejected（spec=add-payload-authoring-and-verify-wip-isolation）：'add-payload-authoring-and-verify-wip-isolation' 方案连续 2 次被评审否决（已自动复评 1 次仍不成立），需人工修订方案或撤销（blocking findings: G1 核心前提「载荷作者缺位、自动通道对 requires_payload 一律前置跳过、策略写死转人工」在 HEAD 不成立。core/admin_auto_exec.py:590-608 的载荷门已改为调用 _draft_choice_payload（同文件 :778-828），从 .fenix/verify-progress/<spec>/test_scenarios.jso。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：孤儿草案注册/晋升预检增加时新性与覆盖核对：比对草案 created/提及提交与 HEAD 关键文件变更，或对超龄孤儿要求人工确认后再晋升评审；评审前亦可对 spec 的「现状前提」做机械引用/路径存在性校验。

## 2026-12-15

### 浪费
- **停滞第28窗回落至14.8分钟创序列新低，429换道9次全救回**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：窗内 6 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）约 889.5 秒 ≈ 14.8 分钟纯墙钟等待，为廿八窗序列（…78.2→33.3→27.4→14.8）连续第三窗回落并创序列最低；零失败零金额损失，唯一 429 死亡 attempt 仅 12.2 秒/0.20 美元。
  - 证据：数据摘要车道级日汇总四行相加 administrator 250.5s/2run + code-fix 400.2s/2run + code-review 86.1s/1run + evolution 152.8s/1run = 889.6s（终态指标行无 total 字段，按聚合行口径相加，与历窗同口径）；抽样档案核对：code-fix-1797183351（code-review 台账修复 run）终态 run_metrics 实测 stalls=3/292.342s 逐项吻合；fenix-harness.log 2026-12-14 当日「provider switched（车道候选环换道）」恰 9 条（样本原因均为 429，如 08:17:46Z spec-review、09:30:17Z/09:30:51Z 两 admin run）；秒挂 run impl-add-iv-workstation-flavors-1797242412-a1 档案尾部 api_retry error_status=429 两次耗尽后 error「Exit code: 1」（12.2 秒/4 轮/0.20 美元），重派 a2 换道 deepseek-flash 132.6 秒收尾。
  - 调查评估：在多车道普遍暴露，停滞最重时段（09:30Z 前后）与 bigmodel 429 限流窗重合，为「provider 限流/拥塞」假说再添旁证；根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），不预设。口径注记：两 admin run（add-payload-authoring 处置）事件侧停滞 76.7s/173.8s，但档案终态 run_metrics 行 stalls=0——换道时计量段重置、终态行只含 deepseek 末段（换道计量漏报既有缺口，见可改进#4），本条停滞合计按事件侧口径与历窗一致。已核实：合计按车道日汇总相加重算、抽 1 档案终态行逐项吻合、9 条换道与秒挂档案 429 原文逐一度核。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：三连降，条件不成立。与存量关系：检测/记账/车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作，本窗四车道日累计均低于 30 分钟预算线、零预算告警；9 次 429 换道全部由候选环救回，唯一 429 死亡 12 秒即重派换道成功。另核实两个离群 run 判读：实现 run impl-add-iv-workstation-flavors-1797236536-a1（573 轮/1649.1 秒/34.08 美元/deepseek-flash，11 任务全量交付）与 evo-1797185527（复核 15 条产 6 草稿，25.36 美元 vs 组中位 7.85）均为工作量驱动的合法离群非浪费。结论：有利走势留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升即按 run_metrics 的 model 字段出停滞-模型对照报告。

### 失误
- **交付物声明写入主树未入库WIP测试文件，守卫拦截blocked 58分钟**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：add-iv-workstation-flavors（IV 工位四形态 spec）的交付物声明把两个仅存在于主树未提交 WIP 的测试文件声明为 modify，交付物守卫（实现收尾对 spec 声明路径做存在性核对的质量门）在实现收尾判定缺件提出异议，spec blocked 约 58 分钟（本地 16:50-17:48）待人工裁决，另烧 1 条 Administrator run（管理员自愈 agent，134.7 秒/151 轮/4.72 美元）调查升级；裁决认定声明过宽移除后管线恢复，交付未损。
  - 证据：ERROR 2026-12-14T08:50:09Z「交付物守卫缺件异议 'add-iv-workstation-flavors'（core/dashboard/static/tests/ivNodeActivityAndTriggerLabel.test.mjs、ivCreatingTextAndVncEntry.test.mjs）— blocked 待裁决，不重派」；裁决提交 f7201fc7d（17:48 本地）diff 实测从 proposal.md 交付物与 tasks.md 2.3 移除两行 kind: modify 声明，改写为「主树未入库的他人 WIP 测试文件不属本 SPEC 交付面」；blocked_stuck 告警 2ed65c273e73 与 b8a1ac1b5248（17:07/17:10 本地，blocked 停滞催办）至今 handled=False 挂尾账。
  - 调查评估：已核实：异议 ERROR 原文、裁决 diff 的移除内容、两告警状态逐一度核；spec 起草于 12-14 16:17（提交 095d7f545），恰在用户 IV 交互会话 WIP 在飞期间，起草面把工作区中用户未入库的测试文件当作声明对象——起草来源未逐行核实（假说：起草时读工作区文件清单或沿用户会话上下文），结论写到形态层。根因：声明在起草期成文时无「声明对象是否已入库」校验，失配只能靠实现收尾的守卫终点拦截加人工裁决。守卫与裁决链均按设计工作（异议→blocked→Administrator 调查→人工裁决→amend 恢复），代价约 1 小时管线延迟加 1 条 admin run。与存量关系：implementer-lane 域交付物声明分诊/争议治理已入库（本例即其仲裁出口按设计命中）；11-06 窗曾记晋升 lint 对「depends_on 在途基线」形态的结构性误判，本次是「WIP 在途」形态的姊妹例，两者共同指向「声明对象存在性判定不感知在途工作」。结论：一次性起草 slip+起草期校验缺口，守卫有效、终点拦截代价可控。
  - 建议：起草/声明成文时对 modify 声明路径做入库预检（git ls-files 核对，路径仅在未提交工作区存在时告警并排除或降级为注记），使此类争议在起草期消解而非实现收尾拦截待裁决；两条 blocked_stuck 尾账随裁决已落地人工清账。

### 可改进
- **幻影成功再添2例429死亡run记success，失败统计失真**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：两个死于 bigmodel 429 限流的 run（实现 run 12.2 秒/4 轮/0.20 美元、裁决复核 run 79.0 秒/31 轮/0.89 美元）被收尾链按 result 行存在记 terminal=success（幻影成功），窗内 runs 统计「失败: 0」失真（实际 ≥2 个 API 死亡）；自省信号面捕获后 2 条升级告警无人消费。分类缺口自 11-14 窗首报以来持续未修，每次 429 收尾密集期复发都污染成功统计并新增老化告警。
  - 证据：告警 b489ffb7c39a 与 816e8e8ef6e4（self_review_phantom_failure，自省分类疑幻影失败信号，2026-12-14T16:00:46Z）分别指向 impl-add-iv-workstation-flavors-1797242412-a1 与 planner-judge-add-iv-workstation-flavors-1797243250-a1；两档案尾部形态一致：api_retry error_status=429 耗尽（前者 2 次）→ error「Exit code: 1」，daemon 侧 terminal=success。
  - 调查评估：在 add-iv-workstation-flavors 实现重派与裁决复核两车道暴露，为 11-14#可改进#1 首报以来的新实例对（此前多窗零复发属 provider 平静非防线生效）。已核实：两 run 档案 429 原文、耗时成本、告警 id 与指向逐一度核。根因同既往结论：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 synthetic（CLI 断流合成占位消息）标记，产物侧失败被记账面吞掉；自查信号止于人工核对，无人值守夜间人工核对滞后即老化。与存量关系：run-resilience 域失败分类能力页未覆盖 CLI 合成收尾形态；该修复在既往自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码（12-03 窗代码级复核：core/agent_runner/runner.py 的 synthetic 判别仅覆盖「Request timed out」单通道）。结论：确定性可修的小改，本窗 2 例均为 429 秒级死亡、产物无损失，代价是失败统计失真与告警噪音。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed/partial」小改，使失败统计不依赖自查信号兜底；两条存量告警比照 12-02 批量清账先例核对后销账。

- **知识fold失败累计24例，sources锚点指向已归档目录两页滞留**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：是
  - 影响：两个 _inbox 候选知识页（dashboard-write-token-and-files-gating.md、iv-agent-phase-time-sinks.md，分别载主树写盘 token 门禁与 IV 各阶段耗时观察）fold（折叠：候选知识页并入域能力页的入库动作）失败滞留，折叠目标页 spec-detail-bento-skin.md 缺这两份内容；该失败形态在 spec/knowledge/log.md 已累计 24 例失败留痕（11-25 起同形），每例滞留至人工重折或下次蒸馏周期，折叠日志留痕不进任何告警面故历窗自省从未捕获。
  - 证据：log.md 12-14 18:30 与 18:38 两行「折叠失败滞留：…spec-detail-bento-skin.md: sources 指向不存在的目录: spec/changes/fix-dashboard-dark-theme-ui-defects」；同日归档提交 2710d9c6a（18:38）把该 spec 移入 spec/archive/2026-12-14-fix-dashboard-dark-theme-ui-defects 并把目标页 sources 锚点改指归档路径（实测行 2）；两页现仍在 spec/knowledge/_inbox/（实测未折叠）；历史同形：11-25 两例、11-27、12-03 各一（antd-v6-modal-portal-theme-trap 等页）。
  - 调查评估：在知识折叠车道暴露。已核实：失败原文、归档移动与锚点改写的先后（两次失败均在锚点改写落地前执行）、两页滞留位置、log.md 24 例累计逐一度核。根因：折叠校验要求 sources 指向的目录存在（core/knowledge.py:719），而同 spec 归档动作会把目录从 spec/changes/ 移入 spec/archive/ 并改写锚点——fold 恰在目录移动后、锚点改写落地前执行即必败；锚点治愈后无自动重试，页面滞留待人工。与存量关系：knowledge-atlas 域折叠管线（退役即删不墓碑）与 _inbox 候选区回填管道已入库，缺口在其与归档链的时序耦合面；失败仅写 log.md 留痕、无告警无重试。结论：时序耦合缺口确定性可修，滞留面随每次「先归档后折叠」交付累积。
  - 建议：①fold 校验对 sources 指向 spec/changes/<X> 不存在时回退解析 spec/archive/*-X（归档目录名含日期前缀，按后缀匹配）；或归档链把锚点改写前置到目录移动同事务；②锚点治愈后对失败页自动重折一次；③盘点 _inbox 现存同因滞留页（含 11-25/11-27/12-03 历史例）随下次折叠交付一并出清。

- **换道run终态计量漏报前段停滞：同窗2新例承接滞留pending**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：provider 候选环换道（failover 切换模型通道）run 的前段停滞不进任何告警面的缺口本窗新增 2 例——add-payload-authoring 两处置 run 事件侧停滞 76.7s/173.8s（合计 250.5 秒），档案终态 run_metrics 行双双记 stalls=0，车道预算与单 run 越线两告警面按终态行取数故对这 250.5 秒停滞失明；既往两例（11-28、12-09）合计漏报约 58 分钟，承接条目滞留 pending 队列。
  - 证据：admin-add-payload-authoring-and-verify-wip-isolation-1797240237 与 -1797240257 档案终态行实测 latency_stalls=0/latency_stall_total_seconds=0.0 且 model=deepseek-flash；同两 run 的换道日志（09:30:17Z/09:30:51Z 前候选=bigmodel.cn@glm-5.3-flash）与数据摘要 api-stall 行（1 次 76.7s、2 次 173.8s，事件侧口径）互证；告警扫描面取数源注释 core/admin_monitor.py:5084「判据（终态 run_metrics 行 latency_stall_total_seconds）」；承接条目 f0260904624f（换道停滞并段）实测 status=pending。
  - 调查评估：重述 2026-12-13#可改进#9（新增：零复发转同窗 2 新例）。已核实：两 run 终态行、换道日志、事件侧聚合三方互证，扫描面取数源代码注释在案。根因同既往裁决：换道时计量段重置，前段停滞只存事件侧，终态行仅含末段，两个告警面按终态行取数即漏报（12-12 窗复核更正口径：前段数据未丢失，缺口在消费面取数单源）。与存量关系：承接已立项（add-chain-failover-stall-carry-in 草稿四件套附于条目 f0260904624f）滞留待人工接受；本窗两例使证据面从 2 例增至 4 例、且首次同一窗双例（换道 9 次中 2 run 受影响）。结论：确定性可修，落地前敞口随每次换道复发。
  - 建议：随自进化接受批次放行 f0260904624f 物化 add-chain-failover-stall-carry-in（消费面并段/对账，不动采集面）；下窗换道复发时按既有四例口径核对告警面漏报。

- **孤儿spec冻结后人工面10条告警挂账，人工呼叫1.6秒三重复**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：add-payload-authoring-and-verify-wip-isolation（载荷作者与 WIP 隔离 spec，11-12 起草、注册误写伪状态文件成孤儿 32 天）12-14 注册评审两轮否决冻结后，人工面挂 10 条未处理告警：3 条同内容「人工呼叫（manual-intervention，人工介入告警）」在 1.6 秒内三重复落账、4 条 Administrator 处置中标记（对应 run 均已终态）、2 条处置记录、1 条 spec-review-rejected 升级——spec 真实待人工裁决（修订或撤销），重复件纯噪音；同秒多重复落账为 12-01 窗双条形态的再发（双→三）。
  - 证据：告警台账实测 10 条 handled=False：50dc704871ee/8740344c1376/07745fc577a6（人工呼叫，created 09:34:28.5/09:34:29.4/09:34:30.1Z 三连）、ae33bd1b3da3/8d3786ac295a/4a880881b2f5/99fb42c93b32（处置中标记，指向 run 1797240257/1797240762/1797240868/1797240869）、11dbbf90678b 与 57236f78da7c（处置记录）、237ed9a7a03e（spec-review-rejected 升级）；STATE.md 实测该 spec status=blocked、frozen=True，error 载 G1 否决依据（核心前提已被 12-06 提交 988f0e9dd 的载荷门实现覆盖）。
  - 调查评估：已核实：10 条告警 id/内容/时刻、STATE 冻结态、G1 引用的实现提交（988f0e9dd 载荷门改走 _draft_choice_payload）逐一度核。机制面缺口（孤儿 32 天未核对时效即注册评审、冻结后仍派发 admin 空壳、重启回扫重派 arbiter、侧车摘要截断）已由 2026-12-14#可改进#1-4 四条 arbiter gap todo 承接，本条不重复立项。残余缺口一：处置中标记在 run 终态后不自动收口（12-01 窗已知形态，同族再添 4 例）；缺口二：升级告警同指纹重复落账根因未查（12-01 窗双条假说「扫描双实例/重试落账」仍未核实，本窗三连加重）。结论：spec 本体一次人工动作（撤销——前提已被 988f0e9dd 覆盖，或按新前提重写）即可出清主告警；重复落账与标记收口随「告警生命周期联动」家族种子一并治。
  - 建议：①人工对该 spec 拍板（倾向撤销：前提已被 988f0e9dd 实现）并清账 10 条告警；②随下次同类事件核查同指纹重复落账根因（升级扫描重入/重试双写两假说），可与告警终态联动种子（pending 条目 bff2ae6556ae）一并立项。

- **接受闸门空转约10天pending 20条，本窗复核净增6条承接**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 即复核判定值得立项的条目，等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 10 天无接受批次（spec/changes/ 最近物化停在 12-05），pending 队列 20 条、最老 12-06T18:55（约 8.2 天）；本窗复核净产 6 条 worth_spec 新草稿全部入队滞留，含评审循环 10 晚 $58.98 无终止、pending 悬置无老化告警、audit 零变化去重等机制承接，缺口修复整体被同一人工卡点阻塞。
  - 证据：.fenix/evolution/items.jsonl 实测 pending 恰 20 条、最老 created_at=2026-12-06T18:55Z；spec/changes/ 53 目录无 12-05 后新物化；本窗复核 run evo-1797185527（25.36 美元，组中位 7.85）收尾自述 15 复核→6 worth_spec（add-review-loop-convergence-gate、add-evolution-pending-aging-warning、add-knowledge-audit-noise-reduction、add-review-convergence-daily-signal、add-gitignore-template-lock-rule、add-self-review-stale-verdict-summary）；存量机制种子 4ff9d350d19d（越线告警出口）、91b761057028（推送滞留告警）、f0260904624f（换道计量并段）、6d204378abf0（env 两面）全部仍在队列。
  - 调查评估：重述 2026-12-13#可改进#8（持续）。已核实：队列计数、最老条目、零新物化、复核产出六草稿（四件套齐备）、四个存量种子状态逐一度核。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；复核管线本窗工作正常，纯人工出口停摆。队列较上窗 21→20（保留清理出清 12-05 批旧条目、复核净增 6 条对冲），方向仍是「清理-增长」对冲而非消费。结论：一次批量裁决即可同时解锁约十条机制线（四存量+六新），持续空转纯因人工面未动作。
  - 建议：在 dashboard 设置页自进化页签对 20 条 pending 批量裁决（优先放行 4ff9d350d19d、91b761057028、f0260904624f、6d204378abf0 四条存量机制种子），或打开 self_evolution.auto_accept 根除排队；已被后续工作兑现或证伪的条目裁决时直接拒绝以免空转立项。

- **audit待人工54条零仲裁约76天，锚点出清结论被推翻（更正）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，对知识真相源规则冲突与过期项的周期巡检）待人工面增至 54 条（上轮 52，+2），语义疑点 escalated 27 条零仲裁、最老 first_seen 2026-09-30（约 76 天），仲裁登记文件至今不存在；同时更正 12-13 窗「锚点悬空半边经体检出清」的结论：12-14 与 12-15 两轮体检复报 env/verify 锚点（源文件第 70 行原样在位），待人工 52→54 即含锚点复报，知识矛盾悬置与逐页核查欠账双线继续累积。
  - 证据：体检日志 12-15 00:00「audit 体检（修 0 / 转写 0 / 待人工 54 / 过 8）」（上轮 12-14 00:01 为 52）；.fenix/knowledge_audit_findings.json 实测 52 条（escalated 27/exempt 20/suspected 5，最老 first_seen 2026-09-30）；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）实测不存在；adjudication-choices-registry.md 第 70 行 env/verify 简写原样在位（12-14#知识真相源#2 已登记该锚点行）。
  - 调查评估：重述 2026-12-12#可改进#5、2026-12-13#可改进#4（语义半边持续；锚点半边按更正纪律显式更正，不回改历史原文）。已核实：体检计数序列、findings 状态分布与最老龄期、仲裁文件缺位、源文简写逐一度核；按体检 upsert 语义（发现集变化整行替换），行在档即最新轮体检仍发现。12-13 窗「锚点出清」判断依据是当轮 findings 零 anchor 条目——被 12-14/12-15 连续两轮复报推翻，实为体检锚点判定在两轮间震荡（同源文有的轮次报、有的轮次不报），该震荡本身是判定精度问题；本窗复核车道已产出 add-knowledge-audit-noise-reduction（零变化去重+锚点判定收窄）草稿承接（evo-1797185527 复核 #9），滞留 pending 队列。根因同前：仲裁只能人工按指纹登记，用户侧约 76 天未执行，属人工闭环缺失非框架缺陷。结论：语义仲裁主欠账持续，锚点判定震荡需一次判据收窄；人工一次登记即可大头出清。
  - 建议：①人工一次性按 findings 台账 27 条 escalated 指纹在仲裁文件登记决定，框架自动消费后提醒即停；②随接受批次放行 add-knowledge-audit-noise-reduction 草稿，修锚点判定震荡与零变化去重。

- **planner-judge纯文本轮53.8%首窗命中，deepseek模型旁证新**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗 1 个 run 命中：裁决复核 run planner-judge-add-iv-workstation-flavors-1797243250-a2 117 轮中 63 轮纯文本（53.8%），为 planner-judge 车道自 11-12 窗后首窗命中；新旁证是该 run 模型为 deepseek-flash——既往 deepseek 段占比极低（11-14 窗实测约 7%），「glm 模型行为漂移」单因假说被弱化。复发敞口为每窗多烧一轮演化复核注意力。
  - 证据：档案终态 run_metrics 逐字段核对吻合（turns=117/text_turns=63/model=deepseek-flash，成本 3.62 美元，停滞 0）；agents/ 模板实测 planner-plan/code-review/code-fix 三模板有「输出纪律（逐轮叙述性输出约束）」节、planner-judge 模板无；同窗夜审 code-review-1797177876（全仓 1648 轮）占比 41.0%（676/1648，glm-5.3-flash），连续第二窗低于 45% 处置线。
  - 调查评估：输出纪律观察线回访。已核实：占比、model、模板覆盖面逐一度核。planner-judge 车道上窗未命中，按现行规则（同车道连续两窗命中才做收敛试验）本窗为首窗留痕，不触发处置。跨模型命中的新旁证与既往观察并存：命中集中在叙述密集车道（裁决复核/出题/审查批派发叙述），指向「车道任务形态驱动叙述产出」与「模型行为漂移」两假说并存，样本不足不裁决。夜审全仓形态序列（12-06 4.1%→12-08 55.1%→12-09 48.8%→12-12 50.6%→12-13 41.8%→本窗 41.0%）连续两窗低于 45%，止损判据（连续 3 轮观察窗占比无压降转模型对照）计数未推进。结论：双向观察留痕，零代码动作。
  - 建议：planner-judge 车道留痕首窗，下窗再命中即构成连窗，届时比照三模板既有做法评估补输出纪律节或按 model 字段做对照；夜审维持按止损判据观察。

## 2026-12-16

### 浪费
- **停滞第29窗回升至51.3分钟，夜审单run停滞37分钟越车道预算线**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗内多个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）3078.3 秒约 51.3 分钟纯墙钟等待，为廿九窗序列（…33.3→27.4→14.8→51.3）三连降后的回升第一窗；大头是夜间全仓代码审查 run 单 run 停滞 2218.9 秒（37.0 分钟）越过 code-review 车道 30 分钟日预算线。零失败零金额损失，停滞全部在成功 run 内被编排层吸收。
  - 证据：车道级日汇总四行相加 administrator 67.6s + code-fix 696.1s + code-review 2218.9s + evolution 95.7s = 3078.3s；夜审 run code-review-1797264046（夜间全仓审查，manifest scope=full 411 文件、1552 轮、3.14 小时、成本 131.46 美元）终态 run_metrics 实测 stalls=21/max=311.9s/total=2218.9s；窗内 provider 换道零出现（全日志末次换道停在 12-14），终态行与事件侧口径一致；告警面正常落账 3 条——单 run 越线告警 7dce562fd37a（夜审累计停滞 2219s 占墙钟 19.7%）与 2deefaa6ca61（code-fix-1797277430 停滞 355s）、车道预算告警 94c50534054f（lane=code-review 当日累计 2219s 超 30 分钟）。
  - 调查评估：在夜间审查与 code-review 台账修复批两车道暴露。已核实事实：合计按车道日汇总相加重算、夜审档案终态行逐字段吻合、窗内全日志「provider switched」零命中；摘要「在跑/无终态 1」经核实为窗界处新起的夜审 run code-review-1797350549 正常起点、非滞留残留。本窗两次计划内陈旧自愈重启（daemon 检测磁盘代码比进程内存旧后的空闲重启，本地 08:57 与 09:56）排水均为 0 秒、零在飞 run 被杀，「重启杀在飞」家族继续未复发。窗内唯一超 300 秒升级线样本为夜审单轮 311.9 秒，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现，属 success 豁免面（曾停滞但正常完成的 run 不升级）设计内沉默。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 14.8 为序列最低、本窗 51.3 是回升第一窗，条件不成立。与存量关系：检测/记账/车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作且本窗真实落账；换道计量漏报缺口（告警面按终态行取数、换道 run 前段停滞失明）本窗因零换道无复发面。结论：回升第一窗留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升即按 run_metrics 的 model 字段出停滞-模型对照报告；越线告警清账与出口缺口见可改进条目。

### 失误
- （当日无）

### 可改进
- **[arbiter:add-payl] choice 升级告警无裁决收口护栏**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：携带 SPEC 裁决键的升级告警可被「标记已处理」无裁决收口：告警面出清但 SPEC 永滞 blocked+frozen 成僵尸条目，裁决出口（三键）随告警消失，后续只剩回扫重派调查；人工清账与执行裁决在告警面上无区分标记，批量清账易误伤裁决包
  - 证据：.fenix/admin_alerts.json 237ed9a7a03e（spec-review-rejected kind，携 revise_reproposal/force_advance/abandon 三 choices）handled=true@2026-12-16T01:34:38Z 且 action_taken=null、result=null；STATE 该 SPEC 零变化（仍 blocked+frozen）、无对应 choice 执行 run；同族先例 todo.md 12-15 段记录人工批量清账尾账节奏（10→8→继续）；触发 run_id=arbiter-add-payload-authoring-and-verify-wip-isolation-1797385385（签名 add-payload-authoring-and-verify-wip-isolation::manual-intervention，来源 startup）
  - 调查评估：触发信号 manual-intervention（spec=add-payload-authoring-and-verify-wip-isolation）：人工呼叫：检查 SPEC add-payload-authoring-and-verify-wip-isolation 出现什么问题并尝试处置。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：对 choices 非空的 kind=escalation 告警，handled 收口要求显式 action_taken（选中 choice 或显式 waive 注记）二选一，缺省拒绝并提示；或 SPEC 侧滞留 blocked+frozen 超阈值且关联升级告警已收口时，发新告警提示「决策面悬空待补拍板」

- **[arbiter:add-payl] arbiter 回扫重派判重**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：daemon 每次重启回扫对同一未裁决人工呼叫重复消耗 arbiter run（单次约 1.4-1.8 USD / 10 万+ input tokens），结论永不变化；SPEC 拍板越晚烧得越多
  - 证据：12-16T01:43:05Z source=startup 对仍 pending 的 50dc704871ee 第 4 次派发 arbiter（前 3 次 1797240869/1797245003/1797261941 均在 12-14，结论一致 escalate 无新事实）；.fenix/logs/fenix-harness.log 12-14T09:35:24Z 已有「链终点件抑制 arbiter 回派（自环守卫）」对 spec-review-rejected 件生效，但 manual-intervention 人工呼叫件不在守卫覆盖内；触发 run_id=arbiter-add-payload-authoring-and-verify-wip-isolation-1797385385（签名 add-payload-authoring-and-verify-wip-isolation::manual-intervention，来源 startup）
  - 调查评估：触发信号 manual-intervention（spec=add-payload-authoring-and-verify-wip-isolation）：人工呼叫：检查 SPEC add-payload-authoring-and-verify-wip-isolation 出现什么问题并尝试处置。Arbiter 调查判定为框架缺口——修复涉及框架代码或产品面变更，超出处置白名单，记 todo 由自进化统一立项。
  - 建议：回扫派发前按（spec+signal_type+终态结论已存在）查重：同告警已有 arbiter 报告且结论为 escalate 时跳过重派或按指数退避（如 24h/72h/7d 三档）；将 manual-intervention 人工呼叫件纳入既有自环守卫同一判重面

- **单run停滞越线告警积压22条，两个机制承接种子被保留清理删除（恶化）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：单 run API 停滞累计越线告警（run_stall_budget_warning，warning 级可见性信号：success 终态不豁免、纯留痕无处置动作）台账积压 22 条全部未处理，较上窗点名 21 条微增——本窗新增 3 条恰为窗内停滞 run，12-06/12-07 老批已由人工出清、12-08 起批次仍在；越线判据每窗必然落新条、只进不出，且消费出口与推送滞留两个机制承接种子已从条目台账消失。
  - 证据：告警台账实测未处理 22 条，最早为 31d378354bf2（code-fix-1796758373 停滞 976s 越线告警，12-08T20:38Z）；本窗新增 7dce562fd37a、2deefaa6ca61 与 94c50534054f 三条与对应 run 档案终态行逐项吻合；items.jsonl（自进化条目台账）按 id 检索实测 4ff9d350d19d（越线告警消费出口承接）与 91b761057028（推送滞留告警承接）零命中——两条子已被保留清理（pending 有界配额的配额外裁剪）删除。
  - 调查评估：在告警生命周期消费面暴露，重述 2026-12-13#可改进#1（恶化+承接蒸发）。已核实事实：22 条 handled 状态逐条读出、新增 3 条与档案终态行互证、两种子台账消失逐一度核。根因同前：越线告警按入库设计为可见性纯留痕（cost-observability 域 api-stall-observability 能力页现行口径「可见性纯留痕与升级档受控重派显式划界」），无随 run 归档的自动过期、无按日聚合；人工清账持续发生（12-06/07 批已出清）但节奏慢于产出。与存量关系：唯一承接 4ff9d350d19d 被清理删除后缺口回到无承接状态——与 12-02 窗 quality-gates 种子蒸发同型；保护件 evo-evolution-item-retention-pending-quota（pending 有界配额保护，已合入未归档）未能阻止机制种子出清，属其规则未入真相源生效链或裁剪在保护面之外，两假说并存不预设。结论：出口缺口确定性可修，承接需重新登记。
  - 建议：①随自进化接受批次重新登记并放行「越线告警随 run 归档自动收口或按日聚合」出口条目；②存量 22 条先行人工批量清账（底层停滞窗口均已翻页，注记指向对应 run）；③顺带推动 evo-evolution-item-retention-pending-quota 归档收尾并核实种子蒸发通道。

- **散件收编choice双执行残留同窗再发2例，失败留痕尾账增至3条（恶化）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：主树散件 WIP（tracked 未提交改动滞留）处置链本窗两次走完「admin run 直写主树提交→框架统一执行器机械重执行同一 choice 撞空清单」的双执行残留，各留 1 条 ERROR 与 1 条失败处置留痕（handled=False 滞挂）；机制面零缺陷零空提交，实损为 2 次空转执行——该族失败留痕存量已达 3 条（12-11 一例 + 本窗 2 例），持续挂超期提醒面。
  - 证据：第一链：signal 告警 ca7543caa728（1 个文件散件滞留）唤起 Administrator run admin-fenix-harness-1797323234→16:31 直写提交 557a3b6e8（dashboard 项目/SPEC 深链 tab 题收编）→16:34:37 ERROR「处置 choice 执行失败 choice_id=commit_stray_wip：信号清单内文件已全部不在当刻工作区改动中（同指纹一次性告警，清单陈旧），不产生空提交」+ 失败留痕 cf695ed62af1 handled=False；第二链同构：e4f03419dfdf（18 个文件：17 个 agents/*.md 提示词 + 1 个测试）→admin-fenix-harness-1797329537→18:18 直写提交 13f54821f（agents 提示词标点/折行规整批）→18:24:16 ERROR + 失败留痕 d549a79c7d44 handled=False（同分钟成对的处置中标记 024045623a9f 已自动收口）。
  - 调查评估：在 maintree_stray_wip_stale（主树 tracked 散件滞留盘点信号）升级处置链收尾时暴露，重述 2026-12-13#可改进#2（恶化：同窗再发 2 例，两例的 admin run 均已把清单文件整批入库致清单陈旧）。已核实事实：两链的 signal→唤起→直写提交→ERROR→留痕时序逐一度核，提交内容与清单文件吻合；执行器两次均拒绝空提交，按 admin-ops 域 adjudication-actions 能力页「交集为空返回明确 error、不产生空提交」设计工作；源信号均由认领核销（指纹文件集全部入库且集合 clean 时自动核销）自动收口。根因同前窗：run 已用直写 git 提交达成 choice 语义后，框架收尾仍机械重执行同一 choice，撞上必空清单必然失败，失败记录按 scope-guard（失败记 failed 保留待重审）设计滞留——执行前置对账未落地。与存量关系：同族存量尾账 c675bf11d57c（12-11 失败留痕）仍 pending，加本窗 2 条共 3 条；另 61c396a5d7e6（untracked info 留痕）已由人工清账（handled=True）。结论：机制小改明确可起草，一次批量清账即出清。
  - 建议：①闭环出口 choice 执行前先做结果对账（复用认领核销同款机械判据：清单文件集全部入库且工作区 clean 即跳过执行并注记「已由处置动作达成」收口）；②人工按先例批量清账 3 条失败留痕（注记指向提交 557a3b6e8、13f54821f）。

- **幻影成功2条自查告警挂满24小时，收尾分类缺口持续开放（恶化）**
  - 自进化：问题成立 / 建议不合理 / — 不需要
  - 影响：死于 429 限流的 run 被收尾链按 result 行存在记成 success 的分类缺口（幻影成功）本窗零新实例（窗内零 429 事件、11 个 run 记账零失真），但对应 2 条自省升级告警龄期恰满 24 小时并进入超期提醒循环；修复缺位下每次 429 收尾期复发都会再污染成功统计并新增老化告警。
  - 证据：告警 b489ffb7c39a 与 816e8e8ef6e4（self_review_phantom_failure，自省分类疑幻影失败信号，均 2026-12-14T16:00:46Z 创建）分别指向 impl-add-iv-workstation-flavors-1797242412-a1（12.2 秒 429 秒挂实现 run）与 planner-judge-add-iv-workstation-flavors-1797243250-a1（79 秒 429 死亡裁决复核 run），handled=False 至窗末恰 24.0 小时，即数据摘要「超24h 未处理提醒 2 条」本体。
  - 调查评估：重述 2026-12-15#可改进#2（恶化：告警从新建进入超 24 小时提醒循环）。已核实事实：两告警台账字段与龄期、窗内零 429 逐一度核。根因同既往十余窗结论：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 synthetic（CLI 断流合成占位消息）标记；自查信号按设计止于人工核对（负控豁免面正常），无人值守夜间人工核对滞后即老化。与存量关系：core/agent_runner/runner.py 的 synthetic 判别仍仅覆盖「Request timed out」单轮超时通道（12-03 窗代码级复核，窗内无相关改动）；该修复在既往自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码。结论：确定性可修的小改，本窗零复发属 provider 平静非防线生效。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed/partial」小改，使失败统计不依赖自查信号兜底；两条存量告警比照 12-02 批量清账先例核对后销账。

- **自进化接受闸门零物化pending涨至30条，窗内复核净产6条（恶化）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 11 天无接受批次（spec/changes/ 最近物化停在 12-05），pending 队列从 20 条涨至 30 条、草稿目录同步 30 个、最老登记 12-09T19:13Z（约 6.3 天）；窗内复核 run 净产 6 条新草稿全部入队滞留，多条机制承接被同一人工卡点阻塞。
  - 证据：items.jsonl 实测 pending 恰 30 条、drafts 目录 30 个，台账已无任何含 decided_at 的条目；窗内 evo-1797272463（自进化复核 run，627 轮 50.2 分钟）复核产出 6 条新 pending（12-14T19:11Z 登记）：8639fc375e2f（自省摘要把组墙钟误标为单 run 时长，初筛离群失真）、6f2cc3eed303（核销锚 8 天 3 次续审未收敛清锚零进展判定无明细）、90d31e52a426（warmup 预热门超时被误归因为应用不可达）、af78fcdad960（场景修订预算 2 次耗尽无落账——其方向已由本窗提交 c24b863c7 上限默认 2→4 部分兑现）、cf12d34b418c（漂移伴生良性升级告警再添 5 条）、f008f82aacb7（台账误闭环两条真实缺陷悬挂 5 天）；存量机制种子 f0260904624f（换道计量并段）与 73545eac675e（续跑核销误闭环）仍在队列。
  - 调查评估：重述 2026-12-15#可改进#6、2026-12-13#可改进#8（恶化：20→30 条）。已核实事实：队列计数、最老条目、零 decided_at、复核产出六草稿逐一度核。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；复核管线本窗工作正常。队列「保留清理出清旧条（含 4ff9d350d19d、91b761057028 两个机制种子，见越线告警条目）」与「复核净增」并行，方向仍是清理-增长对冲而非消费。结论：一次批量裁决可同时解锁约十条机制线；已被后续工作兑现的条目裁决时可直接拒绝以免空转立项。
  - 建议：在 dashboard 设置页自进化页签对 30 条 pending 批量裁决（优先放行 f0260904624f、73545eac675e、8639fc375e2f 等机制承接；af78fcdad960 已由 c24b863c7 部分兑现可拒绝），或打开 self_evolution.auto_accept 根除排队。

- **audit待人工54条两轮体检零变化，仲裁登记文件仍未创建（持续）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，对 spec/knowledge 规则冲突与过期项的周期巡检）待人工面 54 条零收敛：12-15 与 12-16 两轮体检结果逐字一致「修 0 / 转写 0 / 待人工 54 / 过 8」，人工仲裁登记文件至今不存在（escalated 27 条最老 first_seen 2026-09-30 约 77 天），知识矛盾悬置持续。
  - 证据：spec/knowledge/log.md 尾两行体检记录（12-15 00:00 与 12-16 00:03）逐字一致；.fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费的文件）实测不存在；todo.md 仍载 12-04/12-05 批锚点悬空行（push-git-env-precheck 的 N/A 等）与 12-14 节 env/verify 行；降频提醒生效后窗内零 audit 聚合提交。
  - 调查评估：重述 2026-12-15#可改进#8、2026-12-13#可改进#4（持续，连续多窗零进展）。已核实事实：体检日志序列、仲裁文件存在性、todo 锚点行在档逐一度核；按体检 upsert 语义（发现集变化整行替换），待人工 54 恒定即两轮体检发现面完全相同（含 12-15 窗已核实的 env/verify 锚点复报——该复报曾推翻 12-13「锚点出清」结论）。根因同前：语义矛盾仲裁与锚点修正只能由人工按指纹执行（框架仅提醒与登记），用户侧长期未执行，属人工闭环缺失非框架缺陷。与存量关系：体检误报判据收窄已有承接草稿 add-knowledge-audit-noise-reduction 滞留 pending 队列（与接受闸门条目同卡点）。结论：人工一次登记即可大头出清，欠账本体不因降频消解。
  - 建议：人工一次性按 findings 台账 27 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定，框架检查点自动消费后提醒即停；锚点行按 knowledge-atlas 域锚点目录级放行规则逐页核查销账。

- **main聚合推送缺位再滞留73提交约21小时，承接种子被清理（恶化）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：本地 main 领先远端 origin/main 73 个提交（12-15 03:14 起的台账修复批、IV 工位合回相关提交、自省与体检留痕），滞留至今约 21 小时未上 GitHub——这批交付为单机孤本，备份缺失风险随滞留时长线性累积；通道缺位本体第六窗持续，仍靠 todo 写后推送等偶发通道顺带覆盖。
  - 证据：git rev-list --count origin/main..main 实测 73；最老未推送提交为 086ed61f3 等（12-15 03:14 本地台账修复批），最新 7f2fe17c2（12-15 18:22 勾销提交）；窗内该仓零推送尝试（fenix-harness.log 无相关行）；12-13 窗点名的 38 提交批已于 12-12 20:13 被顺带推送出清后新批再次累积；承接条目 91b761057028（推送滞留告警）已被保留清理删除。
  - 调查评估：重述 2026-12-13#可改进#7（恶化：存量出清后新批 73 提交再滞留约 21 小时）。已核实事实：领先数、最老滞留提交时刻、窗内零推送尝试逐一度核。根因同前五窗：main 聚合提交无常规推送通道——todo 写后推送只覆盖 todo 相关提交，已终态 spec 的后续 merge 与框架自动提交（台账修复批、勾销提交）无触发面，「滞留-顺带出清」循环稳定存在。与存量关系：唯一承接种子 91b761057028 已被清理删除，缺口回到无承接状态（与越线告警出口种子同窗蒸发）。结论：功能零损失、备份单点风险线性放大；人工一次 git push 即可即时出清存量。
  - 建议：①短期人工 git push 一次出清 73 提交存量；②重新登记「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」承接条目并随接受批次放行。

- **夜审纯文本4.4%三连窗低位，evolution首窗命中50.9%，admin边缘样本压线**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗三向：夜审全仓形态回落至 4.4%（连续第三窗低于 45% 处置观察线）；evolution 车道首窗命中（169 轮中 86 轮占 50.9%）；admin 车道出现占比 58% 但轮数恰 100 的边缘样本（未过双条件线）。
  - 证据：三个 run 终态 run_metrics 逐字段核对：code-review-1797264046 turns=1552/text_turns=68（4.4%）；evo-1797271560 turns=169/text_turns=86（50.9%，model=glm-5.3-flash，零停滞、653.4 秒成功收尾）；admin-fenix-harness-1797329537 turns=100/text_turns=58（58%，散件收编处置 run）；全仓形态序列回源：12-06 窗 4.1%→12-08 窗 55.1%→12-09 窗 48.8%→12-12 窗 50.6%→12-13 窗 41.8%→12-14 窗 41.0%→本窗 4.4%。
  - 调查评估：输出纪律观察线回访。已核实事实：三 run 占比与 model 字段按档案终态行核对一致；agents/ 模板实测 planner-plan/code-review/code-fix 三模板有输出纪律节、administrator 与 evolution（自进化复核）车道无。夜审三连窗低于 45% 使「连续 3 轮观察窗占比无压降才转模型版本对照」的止损计数保持归零，全仓形态震荡区间未收敛，归因不预设（全仓父 run 批派发叙述不在纪律节约束面 vs 模型行为漂移，两假说并存）。evolution 命中为该车道首窗（既往最高 30.7% 未过线），按现行规则（同车道连续两窗命中才做收敛试验）留痕不触发处置；admin 边缘样本若下窗再现即构成该车道第二窗。与存量关系：响应机制 evo-text-turn-inflation-response 的输出纪律仅覆盖三模板车道；收敛试验/模型对照通道的承接种子已被清理删除，仍无承接。结论：观察留痕，零代码动作。
  - 建议：夜审维持按止损判据观察；evolution 与 admin 两车道各记首窗/边缘样本，下窗再命中即评估比照三模板补输出纪律节或按 model 字段做对照；模型对照通道需随接受批次重新登记承接条目。

## 2026-12-17

### 知识真相源
- audit 待人工发现：spec/knowledge/domains/project-management/project-description.md：锚点悬空: description/description_en
- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/project-spec-tab-title.md：锚点悬空: tests/specRowClick.test.mjs
- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/frontend-test-scaffold.md：锚点悬空: services/umi；锚点悬空: core/dashboard/static

## 2026-12-18

### 浪费
- **停滞第30窗回落至30.3分钟，429双换道全救回**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗内 8 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）1817.5 秒约 30.3 分钟纯墙钟等待，为停滞序列（…33.3→27.4→14.8→51.3→30.3）三连降后的回落窗；零失败零金额损失、零 429 死亡，两次 429 换道均由候选环救回，交付面健康。
  - 证据：数据摘要第 6 节车道级日汇总五行相加 code-fix 419.3s/2run、code-review 637.7s/1run、evolution 494.2s/2run、fast-track 199.6s/2run、spec-review 66.7s/1run＝1817.5s；夜审 run code-review-1797436825（夜间全仓代码审查，result 行自述 419 个文件已审查完毕全覆盖）glm 段 context metrics 实测 turns=1345/停滞 7 次合计 637.687s/max 128.9s（2026-12-16T18:15:13Z 因 429 换道）、deepseek 段仅 44 轮零停滞收尾；code-fix-1797445641（code-review 台账修复 run）于 18:29:41Z 因 429 换道，deepseek 段单轮停滞 301.7s（round 144，请求体积 1.75MB）；编排救回痕迹恰 2 条 provider switched（原因均为 429）；摘要「在跑/无终态 1」为窗界正常起点非滞留残留。
  - 调查评估：在夜间审查与 code-review 台账修复批（窗内 02:19-03:13 约 55 个台账修复提交）两车道暴露。已核实事实：合计按车道日汇总相加重算、两换道 run 档案终态均 success 且带完整 deepseek 段产物、窗内三次计划内陈旧自愈重启（02:54/04:29/08:04Z）排水均 300 秒窗口零在飞（「no running agents to wait for」，零 SIGTERM）、全窗最长单轮 301.7s 恰过 300 秒升级线但 success 终态被豁免面（曾停滞但正常完成的 run 不升级人工面，有意设计）放行、api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现与之吻合。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 51.3 为回升第一窗、本窗 30.3 即回落，条件不成立。与存量关系：检测/记账/车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作且五车道日累计全部低于 30 分钟预算线、零预算告警；换道 run 终态计量漏报本窗再现一例（见可改进条目）。结论：回落留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；换道计量漏报与越线告警出口两条可行动面见可改进条目，本条零代码动作。

### 失误
- （当日无）

### 可改进
- **换道run终态计量漏报第5例：夜审前段637.7秒停滞失明**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：夜审 run code-review-1797436825 换道前 glm 段停滞 637.7 秒（7 次）已超单 run 300 秒累计越线，但终态 run_metrics 行记 latency_stall_total_seconds=0.0——车道预算与单 run 越线两个告警面对这 637.7 秒停滞失明，为该家族第 5 例（既往 11-28、12-09、12-14 两例）；本例并首次实锤终态行连 glm 段成本与 token 也未并入，承接条目仍滞留 pending 队列。
  - 证据：该 run 终态行实测 latency_stalls=0/latency_stall_total_seconds=0.0/duration_seconds=8158.57（含两段）/cost_usd=3.65/provider=deepseek；同 run glm 段 context metrics（2026-12-16T18:15:13Z 换道时刻落行）实测 turns=1345/stalls=7/合计 637.687s/max 128.9s/input 461837+cache read 约 1535.8 万——后三项均未出现在终态行；对照同窗另一换道 run code-fix-1797445641 因 glm 段（25 轮）零停滞而终态行 301.7s 与事件侧一致（该例不漏，佐证漏报只在「换道前段有停滞」形态发生）；承接条目 f0260904624f（换道停滞并段，附 add-chain-failover-stall-carry-in SPEC 四件套草稿）实测 status=pending。
  - 调查评估：在夜间审查车道暴露，为 2026-12-15#可改进#3 家族第 5 例，本例首次同时拿到两段计量与终态行三方对账。已核实事实如上逐项核对。根因同既往裁决且证据加固：换道时计量段重置、终态行只写末段，告警扫描面按终态行取数（core/admin_monitor.py 取数注释「判据（终态 run_metrics 行 latency_stall_total_seconds）」）即失明；前段数据在事件侧完整在档（数据摘要 api-stall 行即事件侧口径），缺口收窄为消费面取数单源问题——本例新增结论是终态行的 cost_usd 与 input_tokens 同样只含末段，glm 段已实际发生的费用未入终态计量，损失口径比既往结论更宽。与存量关系：唯一承接 SPEC 草稿（消费面并段/对账，不动采集面）附于条目 f0260904624f，滞留 pending 等接受闸门（见接受闸门条目）。结论：确定性可修，落地前敞口随每次换道复发——本窗换道 2 次、其中 1 次即漏 637.7 秒停滞。
  - 建议：随自进化接受批次放行 f0260904624f 物化 add-chain-failover-stall-carry-in（消费面并段/对账，并把终态行成本与 token 一并累入末段前值）；下窗换道复发时按既有 5 例口径核对告警面漏报。

- **幻影成功分类缺口未修，两条自查告警挂满3天**
  - 自进化：问题部分成立 / 建议不合理 / — 不需要
  - 影响：死于 429 限流的 run 被收尾链按 result 行存在记成 success 的分类缺口（幻影成功）本窗零新例（窗内零 API 死亡、失败统计 0 与档案逐一吻合），但对应 2 条自省升级告警龄期恰满 3 天无人消费（数据摘要超期提醒 2 条即此）；修复缺位下每次 429 收尾期复发都会再污染成功统计并新增老化告警。
  - 证据：告警 b489ffb7c39a 与 816e8e8ef6e4（self_review_phantom_failure，自省分类疑幻影失败信号，2026-12-14T16:00Z 创建）实测 handled=False，即摘要「已登记 3 天 0.1 小时未处理」两条本体；窗内 16 个 run 全部正常终态（两个换道 run 均 success 且带完整产物段），零 429 死亡零新例；core/agent_runner/runner.py 的 synthetic（CLI 断流合成占位消息）判别窗内零改动（既往代码级结论：仅覆盖「Request timed out」单轮超时通道）。
  - 调查评估：重述 2026-12-15#可改进#1、2026-12-16#可改进#5（持续：告警龄期从 24 小时到 3 天）。已核实事实：两告警台账状态与龄期、窗内零新例、判别面零改动逐一度核。根因同既往多窗结论：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 synthetic 标记；自查信号按设计止于人工核对（负控豁免面正常），无人值守夜间人工核对滞后即老化。与存量关系：该修复在既往自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码；run-resilience 域失败分类能力页未覆盖 CLI 合成收尾形态。结论：确定性可修的小改，本窗零复发属 provider 平静非防线生效。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed/partial」小改，使失败统计不依赖自查信号兜底；两条存量告警比照 12-02 批量清账先例核对后销账。

- **告警尾账61条：散件链8条与双执行留痕纯尾账空挂**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：未处理告警尾账实测 61 条（disposition 18、escalation 3、signal 40）：散件 WIP（主树未提交改动滞留）链 8 条全链空挂（最老 12-08T18:38Z 约 9.5 天）、散件收编 choice 双执行失败留痕 3 条、载荷作者 SPEC 争议残余 2 条处置记录——底层问题均已解（主树 git status 零输出、争议 SPEC 已归档）但告警不灭，摘要超期第 3 条「处置终态未收口」已挂 47.5 小时。
  - 证据：admin_alerts.json（告警台账）实测：81283395a2a5（escalation，「Administrator 处置终态未收口（run admin-fenix-harness-1797329537）」12-15T16:35Z 创建）即摘要 47.5 小时提醒本体；散件链 pending 8 条（35b4f956cf8d 12-08 最老、95156f9e62b7 42 文件指纹、6af3fa3adcf9 第 2 度复发等）；双执行失败留痕 c675bf11d57c/cf695ed62af1/d549a79c7d44（处置 choice 执行失败的失败处置记录）全部 handled=False；载荷 SPEC 残余 8740344c1376 与 07745fc577a6（处置记录，对应 run 均已终态）pending；当前主树 git status 零输出；窗内另落 4 条 untracked 首现 info（目录型产物集合首现提示，两个新 SPEC 目录创建过程的临时 untracked，属正常瞬时噪音）。
  - 调查评估：合并重述 2026-12-16#可改进#4、2026-12-15#可改进#4 残余（持续）。已核实事实：61 条按 kind 分类构成、上述逐条 handled 状态与龄期、主树净态逐一度核。根因同前：告警生命周期联动（处置收尾 run 组联动、认领核销）已覆盖 signal 类条目回写，但 disposition 失败留痕与「处置终态未收口」看护告警无自动出口；choice 双执行的「执行前置对账」与「处置中标记 run 终态联动收口」两小改未落地（机制种子随保留清理删除后无重新登记）。与存量关系：载荷作者 SPEC add-payload-authoring-and-verify-wip-isolation 已于 12-16 晚随人工拍板归档（spec/archive/add-payload-authoring-and-verify-wip-isolation-1797409651 在档、其两条 escalation 已 handled），孤儿 SPEC 争议 saga 本体闭环，choice 收口护栏与回扫判重两机制缺口转入无实例的休眠状态，残余纯尾账；越线告警与幻影两类尾账见各自条目。结论：一次人工批量清账即可出清存量，机制面待重新登记承接。
  - 建议：①人工批量清账上述尾账（清账注记指向对应提交/归档件：散件链注记主树已净、双执行留痕注记指向提交 557a3b6e8/13f54821f、载荷残余注记指向其归档件）；②随接受批次重新登记「choice 执行前置对账」与「处置终态未收口看护联动收口」两小改承接。

- **单run停滞越线告警积压18条，窗内新增2条出口无承接**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：单 run API 停滞累计越线告警（run_stall_budget_warning，warning 级可见性信号：success 终态不豁免、纯留痕无处置动作）pending 实测 18 条（较上窗点名 22 条净降 4），窗内新增 2 条恰为窗内两个停滞 run——出口缺口下越线判据每窗必然落新条；消费出口承接种子 4ff9d350d19d 仍处于被保留清理删除状态（台账零命中），缺口回到无承接。
  - 证据：新增 2 条实测：baf903f43082（evo-1797437758 累计停滞 329s 占墙钟 27.1%，2026-12-16T16:37Z 落账）与 dbed3c7e1bd2（code-fix-1797445641 累计停滞 302s 占墙钟 45.7%，18:42Z 落账），与两 run 终态计量逐项吻合，均 handled=False；signal_type=run_stall_budget_warning 全台账 pending 恰 18 条；台账按 id 检索 4ff9d350d19d（越线告警消费出口承接，12-09 窗立项）零命中。
  - 调查评估：重述 2026-12-16#可改进#3（部分好转+新增 2 条）。已核实事实：18 条 pending 计数、新增 2 条与档案终态行互证、承接缺失复核逐一度核。根因同前：越线告警按入库设计为可见性纯留痕（cost-observability 域 api-stall-observability 能力页现行口径「可见性纯留痕与升级档受控重派显式划界」），无随 run 归档的自动过期、无按日聚合；人工清账在发生（净降 4 条）但节奏慢于产出。与存量关系：唯一出口承接 4ff9d350d19d 被保留清理删除后无重新登记；附载提醒（admin 处置 run 唤起时同轮附载的超龄告警核查）仍是该族当前唯一自动消费面。结论：出口缺口确定性可修，量级随窗数波动。
  - 建议：①随自进化接受批次重新登记并放行「越线告警随 run 归档自动收口或按日聚合」出口条目；②存量 18 条先行人工批量清账（越线窗口均已翻页，清账注记指向对应 run）。

- **接受闸门空转约13天pending涨至32条，换道承接滞留**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 13 天无接受批次（最近批次 12-05T01:44），pending 队列从 30 条涨至 32 条；换道计量漏报的唯一机制承接 f0260904624f 自 12-10 登记滞留第 8 天，多条机制线被同一人工卡点阻塞。
  - 证据：.fenix/evolution/items.jsonl（自进化条目台账）实测 status=pending 恰 32 条、全台账 grep decided_at 零命中；f0260904624f（换道停滞并段）实测 status=pending；队列最老条目持续滞留且队列净增 2 条，若有任何接受批次发生队列不可能净增（反证窗内零接受）；窗内物化的两个 add-spec-* SPEC（spec/changes/ 在档）与窗内帮助文档交付线连续、系交互会话人工立项非接受批次产物；窗内两个 evo 复核 run（evo-1797437758、evo-1797444371）均正常收尾，复核管线健康。
  - 调查评估：重述 2026-12-15#可改进#5、2026-12-16#可改进#6（恶化：30→32 条）。已核实事实：pending 计数、decided_at 零命中（既往已接受条目随保留清理出清故以队列净增+最老滞留为判据）、种子状态、窗内零 evo 立项物化逐一度核。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障。与存量关系：队列「保留清理出清旧条」与「复核净增」并行；机制种子越线出口 4ff9d350d19d、推送滞留 91b761057028 仍处于被清理删除状态，换道承接 f0260904624f 在队列。结论：一次批量裁决可同时解锁换道计量、越线出口、fold 回退等多条机制线，持续空转纯因人工面未动作。
  - 建议：在 dashboard 设置页自进化页签对 32 条 pending 批量裁决（优先放行 f0260904624f 换道计量并段），或打开 self_evolution.auto_accept 根除排队；已被后续工作兑现或证伪的条目裁决时直接拒绝以免空转立项。

- **audit待人工58条零仲裁，登记文件缺位持续**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，对知识真相源规则冲突与过期项的周期巡检）待人工面 58 条零收敛（12-15 窗 54 条→58 条），人工仲裁登记文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）实测不存在，escalated 27 条零消费持续；12-17 00:01 体检自动修复 2 条为窗内唯一进展，知识矛盾悬置欠账本体不动。
  - 证据：spec/knowledge/log.md 两轮体检记录「12-17 00:01 audit 体检（修 2 / 转写 0 / 待人工 58 / 过 7）」与「12-18 00:01 audit 体检（修 0 / 转写 0 / 待人工 58 / 过 8）」；.fenix/knowledge_audit_arbitration.json ls 实测不存在；.fenix/knowledge_audit_findings.json（体检疑点台账）实测 escalated 恰 27 条；12-17 节 todo 新落 3 条锚点悬空登记（project-description.md、project-spec-tab-title.md、frontend-test-scaffold.md）。
  - 调查评估：重述 2026-12-15#可改进#6、2026-12-16#可改进#7（恶化：待人工 54→58 条）。已核实事实：两轮体检计数、仲裁文件缺位、findings 分布、12-17 新锚点行逐一度核；按体检 upsert 语义（发现集变化整行替换、页内发现清零整行摘除），待人工 58 恒定即两轮发现面基本相同。根因同前：仲裁只能由人工按指纹登记（框架仅负责提醒、龄期计数与自动修复），用户侧长期未执行，属人工闭环缺失非框架缺陷；体检自动修复面在缓慢工作（12-17 修 2）但不覆盖仲裁类。与存量关系：体检误报判据收窄承接草稿（add-knowledge-audit-noise-reduction）滞留接受队列（与接受闸门同卡点）。结论：人工一次登记即大头出清，欠账本体不因提醒降频消解。
  - 建议：①人工一次性按 findings 台账 27 条 escalated 指纹在仲裁文件登记决定（框架检查点自动消费后提醒即停）；②随接受批次放行 audit 降噪承接草稿，压缩锚点类误报。

- **main聚合推送通道缺位：存量出清后5提交再滞留8小时**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：本地 main 领先远端 origin/main 的存量已从上窗 73 提交出清（窗内 5 次推送：本地 00:01/00:12/00:36/10:35/15:42），但最后一次推送之后新落的 5 个提交（fold 失败留痕×2、distill、archive、体检留痕）再滞留约 8.3 小时未上远端——通道缺位本体未修，「滞留-顺带出清」循环以更小粒度持续。
  - 证据：git rev-list --count origin/main..main 实测 5，最老 93ef9e8e5（12-17 15:47 fold 失败留痕）；git reflog show origin/main 显示窗内 5 次「update by push」（12-17 00:01 至 15:42 本地），73 提交存量已随出清；剩余滞留的全部为知识车道框架自动提交（fold 失败留痕、distill、archive、体检留痕）；窗内 daemon 日志零推送失败记录。
  - 调查评估：重述 2026-12-16#可改进#8（好转+缺口原样）。已核实事实：领先数、reflog 推送序列、最老滞留提交逐一度核。根因同前六窗：main 聚合提交无常规推送通道——spec 终态推送只覆盖该 spec 终态流转时刻（窗内两次 SPEC 交付期的推送即旁证），todo 写后推送只覆盖 todo 相关提交，已终态 spec 的后续 merge 与框架自动提交（distill、fold 留痕、体检留痕）无触发面。与存量关系：唯一承接 91b761057028（推送滞留告警）已被保留清理删除，缺口无承接。结论：功能零损失、备份单点风险窗口从约 21 小时缩到小时级但循环仍在，人工一次 git push 即可出清当前存量。
  - 建议：①短期人工 git push 一次出清现存 5 提交；②随接受批次重新登记「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」承接条目。

- **输出纪律观察窗全车道零命中，evolution连窗未形成**
  - 自进化：问题不成立 / 建议合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗全车道零命中：夜审双段合并约 10.7%、evolution 两 run 13.8%/22.0%、code-fix 大批 run 9.8%——上窗 evolution 车道首窗命中未发展为连窗，各车道连窗计数归零，复发敞口暂歇。
  - 证据：run 档案终态计量逐一度核：code-review-1797436825 glm 段 context metrics text_turns=130/1345（9.7%）加 deepseek 段终态行 18/44，双段合并 148/1389 约 10.7%；evo-1797437758 23/167（13.8%）、evo-1797444371 37/168（22.0%）；code-fix-1797445641 终态行 32/325（9.8%）；code-fix-1797446712 23/43 占比 53.5% 但轮数<100 未过双条件线；planner-judge 车道本窗零 run（12-15 窗首窗命中未续），全仓夜审形态序列（12-06 4.1%→12-08 55.1%→12-09 48.8%→12-12 50.6%→12-13 41.8%→12-14 41.0%→12-16 4.4%→本窗约 10.7%）连续多窗低位。
  - 调查评估：输出纪律观察线（2026-11-27 观察窗起）回访，重述 2026-12-16#可改进#9 的观察面（好转：零命中）。已核实事实：各 run 占比与 model 字段按档案双源核对一致；本窗首次拿到换道 run 的双段计量，为该观察线提供了更完整的口径样本。code-review 全仓形态的止损计数（连续 3 轮观察窗占比无压降才转模型版本对照，planner-plan-output-discipline 能力页口径）维持归零；evolution 车道上窗 50.9% 首窗、本窗两 run 均<25%，按「同车道连续两窗命中才做收敛试验」规则连窗未形成；归因不预设（输出纪律节生效 vs 场景结构差异，两假说并存）。结论：正面信号留痕，零代码动作。
  - 建议：按止损判据继续观察；若再现 ≥50% 命中，先核实该 run 的 scope 结构与 daemon 提示词装载时点（排除场景差异假说）再评估模型版本对照；evolution 与 planner-judge 两车道若下窗再命中即比照三模板既有做法评估补输出纪律节。

## 2026-12-19

### 知识真相源
- audit 待人工发现：spec/knowledge/domains/docs-help/help-docs-entry-skill.md：锚点悬空: help/en/
- audit 待人工发现：spec/knowledge/domains/dashboard-frontend/dashboard-shell-first-loading.md：锚点悬空: components/IntroduceRow.tsx；锚点悬空: components/ProjectTable.tsx；锚点悬空: components/ChainPanel.tsx
- audit 语义项转写失败：contradiction（spec/knowledge/domains/code-fix-lane/codefix-night-quiet-window.md × spec/knowledge/domains/code-review-lane/review-ledger-admission.md），请人工核查

## 2026-12-20

### 知识真相源
- audit 待人工发现：spec/knowledge/domains/docs-help/help-center.md：锚点悬空: docs/help

## 2026-12-21

### 浪费
- **停滞第31窗回落至27.4分钟，夜审链单run越线告警如实落账**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 7 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）1642.4 秒约 27.4 分钟纯墙钟等待，为停滞序列（…51.3→30.3→27.4）连续第二窗回落；零失败零金额损失，损失面全在墙钟。夜审续审 run 单 run 停滞 863.8 秒越过 300 秒累计线，越线告警面如实落账 1 条。
  - 证据：数据摘要第 6 节逐 run 行相加 232.2+194.0+863.8+123.4+82.2+66.9+79.9=1642.4 秒，车道级日汇总六行相加 232.2+1057.7+123.4+66.9+82.2+79.9=1642.3 秒（0.1 秒为聚合行舍入差，两口径自洽）；大头 code-review-1797701315（12-20 01:28 本地起跑的全仓续审 run）终态 run_metrics 实测 latency_stalls=8、latency_stall_total_seconds 约 863.8s、max=200.6s，越线告警 819cdda38ae2（单 run API 停滞累计越线 warning，12-19T18:53Z=本地 12-20 02:53 落账）原文「累计停滞 864s 越线（占墙钟 17.6%，墙钟≈4909s）」与档案逐项吻合；全窗最长单轮 200.6 秒低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现与之吻合；六车道日累计全部低于 30 分钟预算线、零车道预算告警。
  - 调查评估：在夜审续审与台账修复批两车道暴露。已核实事实：合计按逐 run 行与车道日汇总双口径重算自洽、最大单 run 档案终态行与越线告警互证、窗内三次计划内重启（12-20T03:22/04:25/12:19Z，本地 11:22/12:25/20:19）Drain 行实测均「waiting runs: []、Drain finished after 0s」，零在飞被杀零 SIGTERM，「重启杀在飞」家族继续未复发；窗内 provider 换道零出现（daemon 日志末次换道停在 12-18T17:53Z）；摘要「在跑/无终态 1」经核实为窗界起跑的夜审 run code-review-1797782693（本地 12-21 00:04）正常起点非滞留残留；初筛离群 run code-fix-1797706233（1164 秒为组中位 301.6 秒的 3.9 倍）经查收尾自述「17 items handled (fixed 17)」且收尾验证全绿，为大批量台账修复的合法工作时长（停滞 232.2 秒仅占墙钟 20%），非浪费。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：连续两窗回落，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作，本窗越线告警面首次对本窗停滞 run 如实落账。结论：回落留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升即按 run_metrics 的 model 字段出停滞-模型对照报告；本窗新增越线告警 819cdda38ae2 随告警出口条目一并处理。

### 失误
- （当日无）

### 可改进
- **幻影成功再添1例429死亡judge run记success，存量告警挂满6天**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：裁决复核 run planner-judge-add-dashboard-shell-first-loading-1797609757-a1 跑 473 秒、76 轮、烧 2.49 美元后死于 bigmodel 429 限流，却被收尾链按 result 行存在记 terminal=success（幻影成功）——窗内 runs 统计「失败: 0」失真（实际至少 1 个 API 死亡）；自省信号面捕获后告警无人消费，且 12-14 窗两条存量幻影告警已挂满 6 天。分类缺口自 11-14 窗首报以来持续未修，每次 429 收尾期复发都污染成功统计并新增老化告警。
  - 证据：档案尾部形态与既往完全一致：api_retry error_status=429 两次耗尽 → model="<synthetic>"（CLI 断流合成占位消息）占位 assistant → run_metrics（duration_s=473.2、turns=76、cost 2.49 美元）→ error「Exit code: 1」，daemon 侧记 success；告警 485850584fff（self_review_phantom_failure，自省分类疑幻影失败信号，12-19T16:01:43Z=本地 12-20 00:01 落账）即摘要「升级告警 1 条（未处理 1 条）」本体；存量告警 b489ffb7c39a 与 816e8e8ef6e4（12-14T16:00:46Z 创建，分别指向 impl-add-iv-workstation-flavors-1797242412-a1 与 planner-judge-add-iv-workstation-flavors-1797243250-a1）handled=False 至窗末恰 6 天（摘要「已登记 6 天 0.1 小时未处理」两条即此）；台账该族 pending 实测 3 条。
  - 调查评估：在 add-dashboard-shell-first-loading 的裁决复核（planner-judge）车道暴露，为 11-14#可改进#1 首报以来的新实例（12-15/12-16 窗零复发属 provider 平静非防线生效，12-15 窗曾再添 2 例）。已核实事实：档案尾部五要素、告警 id 与 created、存量两条龄期、台账 pending 计数逐一度核。根因同既往十余窗结论：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 synthetic 标记；自查信号按设计止于人工核对（负控豁免面正常），无人值守夜间人工核对滞后即老化。与存量关系：core/agent_runner/runner.py 的 synthetic 判别仍仅覆盖「Request timed out」单轮超时通道（12-03 窗代码级结论；本窗 runner.py 窗内唯一提交 a1b7fcd7e 为 add-review-early-exit-takeover 的早退判定交付、core/self_review.py 零改动，均不触及收尾分类）；该修复在既往自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码。结论：确定性可修的小改，本窗 1 例死亡伴生 2.49 美元空烧与统计失真，存量告警龄期持续累积。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed/partial」小改，使失败统计不依赖自查信号兜底；三条存量告警（485850584fff、b489ffb7c39a、816e8e8ef6e4）比照 12-02 批量清账先例核对后销账。

- **token_budget预算告警4条全指向已终态spec，无终局出口空挂**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：token 预算三档告警（cost-observability 域入库能力，按 spec 累计 input token 触发 80%/95% 等档位提醒）台账 pending 实测 4 条，且指向的 spec 全部已终态（pushed）——告警失去消费对象仍空挂，其中 narrow-review-fix-loop 的两条已挂 2 天 11 小时（即摘要超 24 小时提醒 2 条本体）。复发敞口=每次 spec 消耗大预算后交付，80%/95% 档告警都会以「问题已终态、告警不灭」收尾。
  - 证据：告警 f77ce27a0d8b（12-14T14:18Z，spec add-iv-workstation-flavors 累计 81.44M/100M 预算 80% 档）、4025e2ab1835（12-18T05:01Z，spec narrow-review-fix-loop 94.13M/100M 即 94%）与 ff23572208b8（12-18T05:10Z，同 spec 95.83M 即 96% 近满档）、7cd00c05d4f8（12-18T17:01Z，spec add-dashboard-shell-first-loading 88.09M）四条全部 handled=False；STATE.md 实测 narrow-review-fix-loop、add-dashboard-shell-first-loading 均 status: pushed，add-iv-workstation-flavors 亦为既往 pushed 件——三个 spec 交付零损失（narrow-review-fix-loop 收尾 mechanical-all-green），告警纯尾账。
  - 调查评估：在 cost-observability 域预算告警的消费面暴露，本窗新立条目（既往窗该族告警仅零星在台账、未形成触发面盘点）。已核实事实：四条告警 id/created/预算数字、三个 spec 的终态逐一度核。根因：token 预算三档告警按入库设计为「spec 级消耗提醒」，无「spec 终态迁移联动收口」出口——spec 已 pushed 后告警不核验关联对象终态，沿超期提醒循环空挂。与存量关系：与「归档 spec 冻结告警不联动闭合」「散件链上悬置」「处置中标记 run 终态后滞留」同属「告警生命周期与终态无联动」家族（历窗多窗登记，机制种子随保留清理蒸发后无承接），本条是该家族新增触发面（token_budget 维度），非重复立项对象。结论：告警本体与三档判据按设计工作（94%/96% 数字与 spec 实际消耗吻合），缺口纯在生命周期收口，一次联动小改加人工清账即可出清。
  - 建议：spec 终态迁移（pushed/归档/撤销）时联动收口其关联 token_budget 告警（或在告警超期检查时核验关联 spec 已终态即静默闭合留痕）；四条存量告警人工清账（注记指向对应 spec 已交付）。

- **接受闸门空转约16天零接受，pending 29条且机制承接种子全部蒸发**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目等用户在设置页点同意才物化为 SPEC 的人工环节）连续约 16 天零接受（最近批次 12-05T01:44），台账 119 条 decided_at 全为 null、pending 队列 29 条、最老 0235bbe45b41 登记 12-13T18:46Z（约 6.9 天）；历窗多窗点名的全部机制承接种子（换道计量漏报 f0260904624f、越线告警出口 4ff9d350d19d、推送滞留 91b761057028、env 阻塞两面三条、quality-gates 写侧校验 deb14643f2be）已全部不在台账——多条已实证的机制缺口（换道计量漏报历窗 5 例约 58 分钟漏报）回到无承接状态。
  - 证据：.fenix/evolution/items.jsonl（自进化条目台账）python 实测 status 分布 analyzed 86/pending 29/draft_failed 4、decided_at 非空 0 条（grep 计 119 系所有条目均带 decided_at:null 字段，历窗「grep 零命中」口径在本窗应以此精确口径为准）；f0260904624f（换道停滞并段，12-10 立项、附 add-chain-failover-stall-carry-in 四件套 SPEC 草稿）台账检索零命中——上窗点名在队、本窗消失；pending 29 条逐条核对全部为历窗自省登记条目与 arbiter gap 条目，无任何机制 SPEC 承接草稿；窗内物化的 add-review-full-cadence 与 add-review-early-exit-takeover 两 spec 的 spec 提交（07aad9944 12-20 19:32、4f593d060 12-20 11:31）与窗内帮助文档交付线连续、系交互会话人工立项非接受批次产物。
  - 调查评估：重述 2026-12-18#可改进#5（恶化：空转 13→16 天，且蒸发面从「两个种子」扩大到「全部机制种子出清」）。已核实事实：台账状态分布、decided_at 精确口径、种子消失、窗内两 spec 立项来源逐一度核。根因分层：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；种子蒸发与保留清理（pending 有界配额的配额外裁剪）的关系历窗已两假说并存（配额外清理属设计内 vs 保护失守），f0260904624f 是第三次家族实例（12-02 窗 quality-gates/纯文本两种子、12-16 窗越线出口/推送两种子、本窗换道承接），保护件 evo-evolution-item-retention-pending-quota 已实现合回但规则未入真相源生效链。与存量关系：本窗换道零出现（末次换道 12-18T17:53Z）故换道计量缺口零复发，但承接真空意味着下次换道复发时缺口无落地路径。结论：人工一次批量裁决即可出清队列，机制种子需重新登记防继续蒸发。
  - 建议：在 dashboard 设置页自进化页签对 29 条 pending 批量裁决，或打开 self_evolution.auto_accept 根除排队；已被后续工作兑现或证伪的条目裁决时直接拒绝以免空转立项；重新登记换道计量并段、越线告警出口、main 推送滞留三个已蒸发机制缺口的承接条目。

- **audit疑点28条escalated零仲裁约82天，待人工涨至63条**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：知识体检（knowledge audit，对 spec/knowledge 规则冲突与过期项的周期巡检）的待人工仲裁疑点 28 条（contradiction 知识页互斥 27 + duplicate 1）零消费持续，最老 first_seen 2026-09-30 约 82 天，仲裁登记文件 .fenix/knowledge_audit_arbitration.json 仍不存在；12-21 00:00 体检待人工总数涨至 63 条（12-17 窗 58→63），知识矛盾悬置与逐页核查欠账双线继续累积。
  - 证据：.fenix/knowledge_audit_findings.json 实测 status 分布 escalated 28/exempt 20/suspected 5、escalated 最老 first_seen 2026-09-30；12-19 窗新报的 contradiction（spec/knowledge/domains/code-fix-lane/codefix-night-quiet-window.md × spec/knowledge/domains/code-review-lane/review-ledger-admission.md 两知识页互斥）escalated 在档；spec/knowledge/log.md 12-21 00:00 尾行「lint | audit 体检（修 0 / 转写 0 / 待人工 63 / 过 8）」；窗末提交 1c21d04b9（12-20 00:02「todo: audit 疑点升级待人工（聚合）：28 条待人工仲裁（最长龄期 81 天）」）与 todo.md 头部聚合文案吻合；仲裁文件 ls 实测不存在。
  - 调查评估：重述 2026-12-18#可改进#6（恶化：escalated 27→28 条、聚合口径龄期 73→81 天、待人工 58→63 条）。已核实事实：findings 状态分布与最老龄期、12-19 contradiction 在档、体检日志序列、聚合提交、仲裁文件缺位逐一度核。根因同前：仲裁与锚点核查只能由人工按指纹执行（框架仅负责聚合提醒、龄期计数与 disputed 页注记），用户侧长期未执行，属人工闭环缺失非框架缺陷；降频提醒（每周一拍）已生效使提交噪音止住，但欠账本体不因降频消解。与存量关系：体检与提醒机制按设计工作；体检误报判据收窄的承接草稿随保留清理蒸发后无承接（见接受闸门条目）。结论：人工一次按指纹登记即可大头出清，第 83 天提醒已在途。
  - 建议：人工一次性按 .fenix/knowledge_audit_findings.json 的 28 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后提醒即停；锚点悬空行按 knowledge-atlas 域锚点目录级放行规则逐页核查销账。

- **main聚合推送部分好转但缺口原样：3提交滞留3.7小时仍无常规通道**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：本地 main 领先远端 origin/main 3 个提交（12-20 20:14 至 12-21 00:00 的 distill/archive/体检留痕），滞留约 3.7 小时未上远端——较上窗 5 提交滞留 8.3 小时量级收窄（窗内 spec 终态推送与 todo 通道正常工作），但通道缺位本体未修：滞留的全部为框架自动提交（知识蒸馏、归档、体检留痕），仍无常规推送触发面，备份单点风险窗口按小时级持续存在。
  - 证据：git rev-list --count origin/main..main 实测 3（c546c6d00 12-20 20:14 distill add-review-full-cadence、48f8c8fda 20:16 archive evo-add-review-lane-text-turn-convergence、8572cfc47 12-21 00:00 体检留痕）；git reflog show origin/main 显示窗内多次「update by push」、末次推送为 1030b1db2（12-20 20:10 merge implementer branch fenix/add-review-full-cadence）——add-review-full-cadence 与 add-review-early-exit-takeover 两 spec 交付的终态推送通道正常带走存量；此后三个框架自动提交无触发面滞留至今。
  - 调查评估：重述 2026-12-18#可改进#7（部分好转+缺口原样）。已核实事实：领先数、reflog 推送序列、滞留提交构成逐一度核。根因同前六窗：main 聚合提交无常规推送通道——spec 终态推送只在该 spec 终态流转时发生一次（窗内两次 spec 交付的推送即实证），todo 写后推送只覆盖 todo 相关提交，已终态 spec 的后续框架自动提交（distill、archive、体检留痕）无触发面。与存量关系：唯一承接 91b761057028（推送滞留告警）已被保留清理删除，缺口回到无承接（见接受闸门条目）。结论：功能零损失、备份风险窗口收窄但循环仍在，人工一次 git push 即可出清当前 3 提交。
  - 建议：短期人工 git push 一次出清现存 3 提交；随接受批次重新登记「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」承接条目（原种子已蒸发）。

- **告警尾账pending 53条：越线族大幅出清动作未核实，inconclusive_loop成新尾账**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：告警台账（.fenix/admin_alerts.json）未处理实测 53 条（总 150）：untracked 散件 info 20 条（首现 15+滞留 5，文案自述「只提示/只告警不处置」无终局出口）、manual-intervention 8 条（add-payload-authoring 孤儿 SPEC 争议残余，对应 run 均已终态且该 SPEC 已归档）、散件 WIP 链 7 条、token_budget 4 条、幻影自查 3 条、越线 stall 3 条、车道预算 2 条、blocked 2 条、inconclusive_loop 2 条、覆盖缺口 1 条、弃件留证 1 条——多数条目底层问题已解或已翻页，纯剩生命周期尾账。
  - 证据：python 实测 pending 53 条按 signal_type 分组（maintree_untracked_stray_first_sight 15、manual-intervention 8、maintree_stray_wip_stale 7、maintree_untracked_stray_stale 5、token_budget 4、self_review_phantom_failure 3、run_stall_budget_warning 3、lane_stall_daily_budget 2、blocked_stuck 2、inconclusive_loop 2、code_review_coverage_gap 1、code_fix_batch_discarded 1）；上窗点名的越线告警 18 条中 16 条已不在台账（现存仅 59bdecbb0c47 与 f10de026e22b 两条 12-18 存量加本窗新增 819cdda38ae2）——大幅出清但动作归属未核实（人工批量清账或保留清理裁剪两假说并存，不预设）；inconclusive_loop 两条 0d4d99851016 与 b09e37acbe52（12-19T12:37/12:44Z 落账，fix-review-writeoff-chain-and-terminal-dedup 连续 2 轮验证失败归 env 进豁免握手）指向的 spec 已于 12-19 20:51 归档蒸馏交付（merge 70d82d116、distill ae5e3289d），告警未随 spec 终态收口；覆盖缺口告警 e2bdb8811895（12-18T17:49Z，code-review-1797609703 干净收尾但核销锁定、缺口 8.5% 36/422 文件）pending。
  - 调查评估：合并重述 2026-12-18#可改进#3 与 #4（部分好转+构成曝光+新触发面）。已核实事实：53 条构成、越线族 18→3 的出清幅度与残余、inconclusive_loop 指向 spec 的归档事实（STATE 实测 pushed）逐一度核。根因同前：告警生命周期与终态无联动的家族缺口（机制种子随保留清理蒸发后无重新登记），info 留痕类无终局出口；inconclusive_loop 是「问题已解、告警不灭」家族新触发面（豁免握手告警不核验关联 spec 终态）。与存量关系：越线族出清方式未核实不影响「出口缺口未修」的结论——本窗仍新增 1 条越线告警且无消费出口；覆盖缺口告警 e2bdb8811895 是 11-22#可改进#1（覆盖对账门）建议落账后的存量尾账，其指向 run 的缺口形态（核销锁定）与本窗 1797696103 的可续审形态不同，留待按 spec 消费。结论：一次人工按类别批量清账即可出清存量，机制面（终态联动收口+info 终局出口）待重新登记承接。
  - 建议：人工按类别批量清账（untracked info 与散件链注记主树已净或已收编、manual-intervention 注记指向 add-payload-authoring 归档件、inconclusive_loop 注记指向 fix-review-writeoff-chain-and-terminal-dedup 已交付）；随接受批次重新登记「告警与 spec 终态联动收口」及「info 留痕类终局出口」承接。

- **夜审链纯文本50.2%反弹越线，续审形态不再低位震荡主导**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：本窗夜间全仓审查链（主 run + writeoff 锚续审）合计 2805 轮中 1409 轮为纯文本轮（无工具调用的模型回复轮，占 50.2%）：主 run 49.6% 差 0.4 个百分点未过初筛双条件线，续审 50.6% 命中初筛离群——全仓形态从上窗约 10.7% 低位反弹回纪律节落地前基线区间（50.5%-58.2%）下沿；每窗千轮级无工具调用轮的 token 空耗敞口原样。
  - 证据：两 run 档案终态 run_metrics 逐字段核对：code-review-1797696103（12-20 00:02 本地起跑的全仓审查主 run，1035 轮、4922.7 秒、98.96 美元、end_turn 正常收尾）text_turns=513/1035（49.6%）；code-review-1797701315（writeoff_resume 续审，manifest scope=full、273/273 文件全覆盖、redispatch_of=code-review-1797696103、reason=writeoff_resume）turns=1770/text_turns=896（50.6%）、成本 71.36 美元；两 run model 均 glm-5.3-flash；主 run 收尾留 writeoff 锚、续审按锚补齐剩余 273 文件后终局对账全绿（收尾自述「273/273 文件覆盖、零缺失、25 批计划全部完整落地」）。
  - 调查评估：输出纪律观察线（2026-11-27 观察窗起）回访。已核实事实：两 run 占比与 model 字段按档案终态行核对一致、续审 manifest 与 redispatch 链核实。本窗新事实是 writeoff_resume 续审形态命中 50.6%——12-03 窗同形态（code-review-1796154304）仅 5.6% 低位，「续审形态天然低位」的口径被打破，全仓父 run 批派发叙述不在纪律节约束面的假说进一步弱化，震荡主导的判断增强。与存量关系：止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降才转模型版本对照）不成立——12-16 窗 4.4% 与 12-17 窗约 10.7% 两窗压降、本窗反弹，连续无压降计数=1；按现行规则（同车道连续两窗命中才做收敛试验）code-review 车道自 12-18 窗零命中归零后本窗记首窗；收敛试验/模型对照通道的承接种子已被保留清理蒸发，通道无承接（见接受闸门条目）。结论：反弹留痕，本窗不触发处置；夜审链本身交付健康（主 run 留锚→续审补齐全覆盖，11-22#可改进#1 建议的续审救回面按设计工作的正面实证）。
  - 建议：按止损判据继续观察：下窗全仓夜审若再现 ≥50% 命中且连续，先核实批次结构与提示词装载时点再评估模型版本对照；随接受批次重建收敛试验承接条目（原种子已蒸发）；主 run 49.6% 距线 0.4 个百分点的贴线形态与续审命中并存，下窗一并观察。

## 2026-12-22

### 浪费
- **停滞第32窗回升至56.0分钟，自省与复核车道三run越单run越线**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 12 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）3361.7 秒约 56.0 分钟纯墙钟等待，为停滞序列（…51.3→30.3→27.4→56.0）连续两窗回落后的回升第一窗；零失败零金额损失，12 个停滞 run 全部成功收尾，损失面全在墙钟。
  - 证据：数据摘要第 6 节 api-stall 12 行相加 196.8+75.6+239.6+747.8+80.4+354.4+512.8+354.1+161.5+270.2+162.6+205.9=3361.7 秒，与车道级日汇总七行相加 272.3+239.6+747.8+434.8+867.0+431.7+368.5=3361.7 秒双口径自洽；抽 3 个 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）核对吻合：evo-1797790199（自进化复核 run）turns=311、停滞 5 次合计 747.8s、max 287.8s，planner-judge-add-auto-register-new-plugins-1797844132-a1（裁决复核 run）turns=66、停滞 4 次 512.8s、max 178.7s，code-review-1797782693（夜间全仓审查 run）turns=1232、停滞 3 次 239.6s；全窗最长单轮 287.8 秒低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现与之吻合；七车道日累计全部低于 30 分钟预算线、零 lane_stall_daily_budget（车道停滞日累计超阈值告警）。
  - 调查评估：在自进化复核、裁决复核、实现与夜审五车道普遍暴露。已核实事实：合计按逐 run 行与车道日汇总双口径重算自洽，抽 3 档案终态行逐项吻合；窗内 provider 换道零出现（daemon 日志末次换道停在 12-18T17:53Z），排除换道计量分段干扰。停滞最重的三个形态分层：evo-1797790199 一个 run 独占 747.8 秒（占全窗 22%，告警 1c4698ccb3（单 run API 停滞累计越线告警）原文「占墙钟 35.3%，墙钟≈2120s」）；planner-judge-1797844132 的 duration 离群（803.6 秒为组中位 253.5 秒的 3.2 倍）实为停滞驱动——66 轮 run 中 512.8 秒是 API 等待、占其墙钟 63.8%，有效工作仅约 290 秒；上窗每日自省 run review-2026-12-21 自身停滞 419 秒占墙钟 60.9%（告警 b5965086e4，本地 00:21 落账），系自省 run 第二次自身越线（首次 12-11 窗 review-2026-12-10 停滞 345 秒占 49.3%）。初筛离群另两 run 判读为合法离群：impl-add-update-proxy-1797841051-a1 cost 30.02 美元（组中位 9.81 的 3.1 倍）经查为 399 轮全链交付（配置写面/引擎下载面/前端 i18n/dist 重建/帮助文档）的工作量驱动，merge 5495a8744 于本地 16:53 确认交付完成，停滞 354.4 秒仅占其墙钟小头；planner-plan-add-update-proxy-1797843231-a1 为纯文本轮命中（见可改进条目）非停滞主导。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作；出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 27.4 为回落、本窗 56.0 是回升第一窗，条件不成立。结论：回升第一窗留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升即按 run_metrics 的 model 字段出停滞-模型对照报告；本窗新增越线告警随消费出口落地一并出清（见可改进条目）。

### 失误
- （当日无）

### 可改进
- **告警尾账涨至61条，越线族新增4条且自省run自身停滞占墙钟60.9%（恶化）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：告警台账（admin_alerts.json，daemon 运行期人工与自动信号的统一台账）未处理实测 61 条，较上窗 53 条再增 8 条；越线 stall 族（单 run API 停滞累计超 300 秒的 warning 留痕告警）从 3 条涨至 8 条，本窗新增 4 条，其中含每日自省 run 自身停滞 419 秒占墙钟 60.9% 的第二次自身越线；越线告警消费出口（随 run 归档自动过期或按日聚合）仍无承接，越线判据每窗必然落新条、只进不出。
  - 证据：python 实测 pending 61 条构成：maintree_untracked_stray_first_sight（主树未跟踪散件首现 info 留痕）19、manual-intervention（人工介入告警）8、run_stall_budget_warning 8、maintree_stray_wip_stale 7、maintree_untracked_stray_stale 4、token_budget 4、self_review_phantom_failure 3、blocked_stuck 2、inconclusive_loop 2、lane_stall_daily_budget 1、code_review_coverage_gap 1、code_fix_batch_discarded 1、review_429_storm 1；越线族本窗新增 4 条：1c4698ccb3（evo-1797790199 累计停滞 748s 占墙钟 35.3%，12-20T18:49Z）与 8f9973887a/fed301e952/8e23056a92（impl-add-update-proxy 累计停滞 354s、planner-judge-add-auto-register-new-plugins、planner-judge-add-update-proxy 累计停滞 354s，12-21T08:54-09:29Z）；上窗自省 run 越线 b5965086e4（review-2026-12-21 累计停滞 419s 占墙钟 60.9%，墙钟≈687s，本地 12-21 00:21 落账）。
  - 调查评估：重述 2026-12-21#可改进#6（恶化：53→61 条）并登记自省自身越线新事实。已核实事实：61 条按 signal_type 逐类计数，4 条新增越线告警与对应 run 档案终态行互证（evo-1797790199 档案停滞 747.8 秒与告警 748 秒吻合）。根因同前窗：越线告警按入库设计为可见性纯留痕（cost-observability 域能力页口径「可见性纯留痕与升级档受控重派显式划界」），无随 run 归档的自动过期、无按日聚合；出口承接条目 4ff9d350d19d 已被保留清理蒸发后无重新登记，承接 spec evo-add-run-stall-budget-warning（越线告警本体交付件）tasks 4/4 全勾仍滞留 spec/changes/ 活跃区未归档（本窗复核）。新事实评估：自省 run 第二次自身越线且占比首次过六成——每日自省 run 墙钟仅约 687 秒而停滞集中 419 秒，说明自省产出自身正被 provider 长尾拖慢，若恶化将拖长自省节拍并使自省条目的停滞判读自身失真；另 review_429_storm（审查子代理 429 风暴止损信号，fix-review-429-storm-and-run-at-default 刚交付的新信号族）首例告警 2e16890da4（夜审 run code-review-1797782693 有 3 个审查子代理因账户级 429 限流死亡、run 主体停止派发转主循环自审）pending 未处置——止损面首次真实触发属正面实证，但告警本身又成尾账。结论：出口缺口确定性可修，一次人工批量清账加出口落地即可双线出清。
  - 建议：①随自进化接受批次重新登记并放行「越线告警随 run 归档自动收口或按日聚合」出口条目，并顺带归档 evo-add-run-stall-budget-warning；②人工按类别批量清账 61 条（越线 8 条注记指向对应 run、散件 info 与散件链注记主树已净、review_429_storm 注记止损已按设计收场）；③下窗观察自省 run 停滞占比是否持续过半。

- **幻影成功分类缺口未修，3条自查告警挂满7天（持续）**
  - 自进化：问题部分成立 / 建议不合理 / — 不需要
  - 影响：死于 API 错误的 run 被收尾链按 result 行存在记成 success 的分类缺口（幻影成功，污染失败统计）本窗零新例（28 个 run 全部正常终态、失败统计 0 与档案吻合）；但 3 条自省升级告警（self_review_phantom_failure，自省分类疑幻影失败信号）持续无人消费：两条 12-14 创建的已挂满 7 天（数据摘要「超24h 未处理提醒 7 条」中 2 条即此），1 条 12-19 创建的挂 3 天。修复缺位下每次 429 收尾期复发都会再污染成功统计并新增老化告警。
  - 证据：告警台账实测该族 pending 恰 3 条：b489ffb7c3 与 816e8e8ef6（均 2026-12-14T16:00Z 创建，分别指向 impl-add-iv-workstation-flavors-1797242412-a1 与 planner-judge-add-iv-workstation-flavors-1797243250-a1 两个 429 死亡 run）handled=False，即数据摘要「已登记 7 天 0.0 小时未处理」两条本体；485850584f（12-19T16:01Z，指向 planner-judge-add-dashboard-shell-first-loading-1797609757-a1）；窗内 28 个 run 全部正常收尾、零 429 死亡零新例。
  - 调查评估：重述 2026-12-21#可改进#1（持续：告警龄期从 6 天到 7 天，本窗零复发属 provider 平静非防线生效）。已核实事实：三条告警台账状态与龄期、窗内零 429 事件、runs 统计与档案零失真逐一度核。根因同既往十余窗结论：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 assistant 为 <synthetic>（CLI 断流合成占位消息）标记；自查信号按设计止于人工核对（负控豁免面正常），无人值守夜间人工核对滞后即老化。与存量关系：core/agent_runner/runner.py 的 synthetic 判别仍仅覆盖「Request timed out」单轮超时通道（既往代码级结论，本窗窗口内收尾分类相关代码零改动）；该修复在既往自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码。结论：确定性可修的小改，修复未落地期间 429 收尾期复发的污染面与告警老化面原样。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed 或 partial」小改，使失败统计不依赖自查信号兜底；三条存量告警比照 12-02 批量清账先例核对后销账。

- **token_budget预算告警4条全指向已终态spec，无终局出口空挂（持续）**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：token 预算三档告警（cost-observability 域入库能力，按 spec 累计 input token 触发 80%/95% 等档位提醒）4 条全部 pending 空挂，指向的三个 spec 均已终态（pushed）——告警失去消费对象仍沿超期提醒循环空转，其中 narrow-review-fix-loop 的两条已挂 3 天 11 小时（数据摘要超龄提醒 2 条即此）。复发敞口=每次 spec 消耗大预算后交付，80%/95% 档告警都会以「问题已终态、告警不灭」收尾。
  - 证据：告警台账实测该族 pending 恰 4 条：f77ce27a0d（12-14T14:18Z，spec add-iv-workstation-flavors 81.44M/100M 预算 80% 档）、4025e2ab18（12-18T05:01Z，spec narrow-review-fix-loop 94.13M/100M 即 94%）与 ff23572208（12-18T05:10Z，同 spec 95.83M 即 96% 近满档）、7cd00c05d4（12-18T17:01Z，spec add-dashboard-shell-first-loading 88.09M）；三个 spec 均为既往 pushed 件、交付零损失，告警纯尾账。
  - 调查评估：重述 2026-12-21#可改进#2（持续：告警零消费、龄期累积）。已核实事实：四条告警 id/created/预算数字、三个 spec 终态逐一度核。根因同前窗：token 预算三档告警按入库设计为「spec 级消耗提醒」，无「spec 终态迁移联动收口」出口——spec 已 pushed 后告警不核验关联对象终态。与存量关系：与「归档 spec 冻结告警不联动闭合」「散件链上悬置」同属「告警生命周期与终态无联动」家族，机制种子随保留清理蒸发后无重新登记，本条是该家族 token_budget 触发面的存量空挂。结论：一次联动小改加人工清账即可出清。
  - 建议：spec 终态迁移（pushed/归档/撤销）时联动收口其关联 token_budget 告警（或在告警超期检查时核验关联 spec 已终态即静默闭合留痕）；四条存量告警人工清账（注记指向对应 spec 已交付）。

- **接受闸门空转约17天，pending 27条decided_at全空（持续）**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 即复核判定值得立项的条目，等用户在 dashboard 设置页点同意才物化为 SPEC 的人工环节）连续约 17 天零接受，条目台账（items.jsonl）decided_at 非空条目为 0、pending 队列 27 条、最老 08a2466b96 与 0b180a0d12 登记 12-14T16:43-19:11Z（约 7.8 天）；历窗多窗点名的全部机制承接种子（越线告警出口、main 推送滞留、换道计量并段、env 阻塞两面）已不在台账——多条已实证的机制缺口回到无承接状态。
  - 证据：python 实测 items.jsonl：status=pending 恰 27 条、decided_at 非空 0 条、draft_failed 4 条；最老 pending 08a2466b96/0b180a0d12 登记 2026-12-14；窗内物化的 add-update-proxy 与 add-auto-register-new-plugins 两 spec 系交互会话人工立项非接受批次产物（git log 窗内 spec 提交与帮助文档交付线连续）；窗内两个自进化复核 run（evo-1797790199 停滞最重即此件）正常收尾，复核管线健康。
  - 调查评估：重述 2026-12-21#可改进#3（持续：空转约 16 天到约 17 天，队列 29→27 的微降系保留清理对冲非消费）。已核实事实：台账状态分布、decided_at 精确口径、最老条目、窗内两 spec 立项来源逐一度核。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；「保留清理出清旧条」与「复核净增」并行，方向仍是清理-增长对冲而非消费。与存量关系：机制种子全部蒸发后，越线告警出口、main 推送、换道计量、audit 降噪等已实证缺口均无落地路径（与历窗 12-16/12-18 窗「种子蒸发」结论同源，保护件 evo-evolution-item-retention-pending-quota 已实现合回但规则未入真相源生效链）。结论：人工一次批量裁决即可出清队列并重建机制承接，持续空转纯因人工面未动作。
  - 建议：在 dashboard 设置页自进化页签对 27 条 pending 批量裁决（已被后续工作兑现或证伪的条目直接拒绝以免空转立项），或打开 self_evolution.auto_accept 根除排队；裁决时顺带重新登记越线告警出口、main 推送滞留等已蒸发机制缺口的承接条目。

- **audit疑点零仲裁约83天，近3日4条锚点与矛盾行全部未动（持续）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，对 spec/knowledge 规则冲突与过期项的周期巡检）的人工消费面零进展：28 条待人工仲裁疑点（escalated 级，最老 first_seen 2026-09-30 约 83 天）零消费，仲裁登记文件（.fenix/knowledge_audit_arbitration.json，人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）仍不存在；近 3 日既有条目的 4 条锚点悬空与 1 条语义矛盾行全部原样在档（todo.md 行 1820-1822、1826），按体检 upsert 语义（发现集变化整行替换）行在档即最新体检仍发现，知识矛盾悬置与锚点核查欠账双线持续。
  - 证据：ls 实测 .fenix/knowledge_audit_arbitration.json 不存在；grep 实测 todo.md 行 1820（help-docs-entry-skill.md 锚点悬空 help/en/）、1821（dashboard-shell-first-loading.md 三锚点悬空）、1822（codefix-night-quiet-window × review-ledger-admission contradiction）、1826（help-center.md 锚点悬空 docs/help）全部在档；窗内 spec/knowledge/ 提交均为蒸馏与知识页修订（7692cb981、6727f91f5 等），体检欠账面零动作。
  - 调查评估：重述 2026-12-21#可改进#4（持续），并逐条判定近 3 日既有条目 2026-12-19#知识真相源#1/#2/#3 与 2026-12-20#知识真相源#1 均未修复（行在档即未修复，不判闭环）。已核实事实：仲裁文件缺位、四行在档状态、窗内 spec/knowledge/ 提交构成逐一度核。根因同前：仲裁与锚点修正只能由人工按指纹执行（框架仅负责聚合提醒、龄期计数与 disputed 页注记），用户侧长期未执行，属人工闭环缺失非框架缺陷；降频提醒（每周一拍）已生效使提交噪音止住，但欠账本体不因降频消解。与存量关系：体检与提醒机制按设计工作；体检误报判据收窄承接草稿随保留清理蒸发后无承接（与接受闸门条目同卡点）。窗内 add-knowledge-audit-run-at 交付的体检触发时点门（audit_run_at 配置键）属体检调度面优化，不触及仲裁消费面。结论：人工一次按指纹登记即可大头出清，第 84 天提醒已在途。
  - 建议：人工一次性按 .fenix/knowledge_audit_findings.json 的 28 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后提醒即停；四条锚点悬空行按 knowledge-atlas 域锚点目录级放行规则逐页核查销账。

- **planner-plan纯文本51.2%首窗命中，夜审47.8%高位贴线，429止损首触发伴生（持续）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗双向：出题车道 planner-plan-add-update-proxy-1797843231-a1 125 轮中 64 轮纯文本（51.2%）命中初筛双条件线——该车道有输出纪律节（agents/planner-plan.md:203）仍命中，为纪律节落地后该车道的回潮单例；夜审 run code-review-1797782693 1232 轮中 589 轮纯文本（47.8%）未过 50% 线但连续第二窗高位贴线（上窗主 run 49.6%/续审 50.6%）；同 run 另有 3 个审查子代理死于 429 限流触发止损首例（告警 2e16890da4），止损后转主循环自审与 47.8% 高位的伴生关系待下窗观察。复发敞口为每窗千轮级无工具调用轮的 token 空耗。
  - 证据：两 run 档案终态 run_metrics 逐字段核对吻合：planner-plan-add-update-proxy-1797843231-a1 turns=125/text_turns=64/model=glm-5.3-flash（停滞 3 次 270.2s 不主导）；code-review-1797782693 turns=1232/text_turns=589/model=glm-5.3-flash（停滞 3 次 239.6s）；agents/ 模板实测 planner-plan.md:203、code-review.md:200、code-fix.md:219、implementer.md:133 均有「输出纪律」节；告警 2e16890da4（review_429_storm，12-20T17:02Z）原文「run code-review-1797782693 有 3 个审查子代理因账户级 429 限流死亡（连续秒死触发止损线），run 主体已按派发契约停止派发、转主循环自行」；窗内全窗零 run 级 429 死亡（28 run 全 success），子代理层死亡为唯一 429 事件。
  - 调查评估：输出纪律观察线回访，重述 2026-12-21#可改进#7 并更新两面。已核实事实：两 run 占比与 model 字段按档案终态行核对一致，planner-plan 纪律节在位排除「提示词未装载」假说；夜审 47.8% 按档案终态行核实。止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降转模型版本对照）两面均不成立：planner-plan 车道上窗零命中、本窗命中为回潮单例，按「同车道连续两窗命中才做收敛试验」记首窗不触发处置；夜审全仓形态 49.6→50.6→47.8 连续高位但 12-16/12-17 两窗为压降（4.4%/约10.7%），连续无压降计数自上窗起算仅 2 窗未达 3 轮。根因未定、多假说并存（模型输出行为波动/批次结构差异/429 死亡后主循环自审形态），不预设——本窗新旁证是夜审 47.8% 与 3 个子代理 429 死亡同 run：子代理死亡使分批叙述回流主循环，可能与纯文本占比偏高相关，样本一窗不裁决。与存量关系：429 三层节流的止损面（fix-review-429-storm-and-run-at-default 与 evo-add-code-review-429-fanout-throttle，本窗 12:10-14:04 归档入库交付）首次真实触发且按设计收场（停止派发转主循环、run 最终 success、夜审交付完好），属新交付规则的正面首例实证；收敛试验/模型对照通道的承接条目已被保留清理蒸发，无承接（与接受闸门条目同源）。结论：观察留痕，零代码动作；夜审链交付健康（止损→主循环自审→success）。
  - 建议：按止损判据继续观察：planner-plan 若下窗再命中构成连窗，届时按 model 字段做模型对照与提示词收敛试验；夜审若再现 ≥50% 命中且连续满 3 轮无压降，先核实批次结构与 429 死亡形态再评估模型版本对照；随接受批次重建收敛试验承接条目。

- **main聚合推送通道缺位本体未修，本窗存量零滞留（部分好转）**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：本地 main 领先远端 origin/main 实测 0 提交——上窗点名的 3 提交滞留已被窗内 SPEC 终态推送与 todo 写后推送顺带出清，备份单点风险窗口本窗为零；但通道缺位本体（main 聚合提交无常规推送触发面）未修，「滞留-顺带出清」循环会随下一个无 todo/spec 终态触发的提交批再现。
  - 证据：git rev-list --count origin/main..main 实测 0；窗内推送痕迹：add-update-proxy（merge 5495a8744，本地 16:53）与 add-auto-register-new-plugins（merge af80ea949，17:47）两 spec 交付的终态推送通道正常工作，随后的 archive/distill 提交（e40c4c766、7692cb981，17:55）亦在远端；窗内零推送失败记录。
  - 调查评估：重述 2026-12-21#可改进#5（部分好转：存量出清、缺口原样）。已核实事实：领先数 0、窗内两次 spec 终态推送与框架自动提交均在远端（git log 双向核对）逐一度核。根因同前七窗：main 聚合提交无常规推送通道——spec 终态推送只在该 spec 终态流转时发生一次，todo 写后推送只覆盖 todo 相关提交，已终态 spec 的后续框架自动提交（distill、archive、体检留痕）无触发面；本窗零滞留纯因窗内恰好有两次 spec 交付周期性带走存量，属时机非修复。与存量关系：唯一承接种子（推送滞留告警）已被保留清理蒸发后无重新登记（与接受闸门条目同卡点）。结论：功能零损失、当前零风险窗口，但缺口本体确定性存在，机制面待重建承接。
  - 建议：随接受批次重新登记「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」承接条目；无存量需补推。

## 2026-12-23

### 浪费
- **停滞第33窗骤降至4.5分钟创序列新低，六run全成功零失败**
  - 自进化：问题不成立 / 建议合理 / — 不需要
  - 影响：窗口内 6 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）272.4 秒约 4.5 分钟纯墙钟等待，为三十三窗序列（…51.3→30.3→27.4→56.0→4.5）的骤降并创序列最低位（此前最低 12-08 窗 14.9 分钟）；零失败零金额损失，6 run 全部成功收尾。
  - 证据：数据摘要第 6 节三行 api-stall 相加 65.7+79.3+127.4=272.4 秒；抽三 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）逐项吻合：admin-fenixd-1797942357（Administrator 处置 run）stalls=1/65.7s、code-review-1797870887（夜间审查顺延收尾）stalls=1/79.3s、evo-1797876619（自进化复核 run）stalls=1/127.4s；全窗最长单轮 127.4 秒远低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现与之吻合；三车道日累计全部低于 30 分钟预算线、零车道预算告警。
  - 调查评估：在处置、审查顺延收尾与自进化复核三车道零星暴露，量级为历史新低。已核实事实：合计按聚合行相加并抽三档案终态行逐项吻合；窗内 12-22T01:04 与 03:10 两次计划内重启排水均 0 秒空排水（日志 Drain 行 remaining runs: []、无 SIGTERM），「重启杀在飞」家族继续未复发；三 run 终态行与事件侧口径一致，无换道计量分段干扰。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 56.0 回落、本窗 4.5 再落，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作。结论：有利走势留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升再按 run_metrics 的 model 字段出停滞-模型对照报告。

### 失误
- （当日无）

### 可改进
- **code-review顺延收尾纯文本53.8%再命中，收敛试验承接仍缺**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：夜间审查窗口档顺延收尾 run code-review-1797870887（scheduled 周期审查窗 12-21 00:04 起跑后跨窗顺延，本段覆盖 15 文件、22.6 分钟 379 轮）纯文本轮 204/379 占 53.8%，命中初筛双条件线（轮数>100 且占比>50%）——code-review 车道自 12-22 窗零命中归零后重新记首窗，每窗千轮级无工具调用轮的 token 空耗敞口延续。
  - 证据：档案终态 run_metrics 逐字段核对：turns=379/text_turns=204/duration_s=1354.4/model=glm-5.3-flash；manifest-code-review-1797870887.json（审查清单）实测 review_kind=scheduled、scope=window、window_start=2026-12-21T00:04:53+08:00、redispatch_of=None（续审挂接为空即窗口档本体非续审）；该 run 深扫 stall=1/max=79.3s、中途 stderr=0（另 1 条已知 CLI 启动噪声）；同窗其余 run 纯文本占比均低位（evo-1797876619 18/89=20.2%、自省 run 零命中）。
  - 调查评估：在 code-review 车道 12-21 夜审窗口的顺延收尾段暴露。已核实事实：占比、model、档位与窗口归属按档案+manifest 双源核对一致；15 文件窗口档跑 379 轮偏高（4 个子代理分片、Bash 104 次、Read 65 次），纯文本集中在批派发叙述与收尾叙述。止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降才转模型版本对照）不成立：12-21 窗续审 50.6% 首窗、12-22 窗 47.8% 未过线使计数归零、本窗 53.8% 重新记首窗，连窗计数=1。根因未定、多假说并存（模型输出行为波动/窗口档收尾段批派发叙述形态差异），不预设。与存量关系：输出纪律节在 agents/code-review.md 在位（12-02 窗已排除提示词未装载假说）；收敛试验/模型对照通道的承接条目已被保留清理蒸发后无重新登记（12-21 窗结论，本窗复核无变化）。结论：首窗留痕，零代码动作；承接缺失使下窗若构成连窗仍无落地路径。
  - 建议：按现行规则留痕观察；下窗 code-review 若再命中构成连窗，届时按 model 字段做模型对照与提示词收敛试验；随接受批次重建收敛试验承接条目（原种子已蒸发）。

- **告警尾账56条微降出口缺口原样，窗内新建6条全部当日闭环**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：告警台账（admin_alerts.json，daemon 运行期人工与自动信号的统一台账）未处理实测 56 条（上窗 61，净降 5），超龄升级提醒 7 条：幻影自查 2 条满 8 天、散件 WIP（主树未提交改动滞留）1 条近 7 天、token_budget（按 spec 累计 token 触发的预算档位告警）2 条满 4.5 天、另 2 条未逐条展开。正面面：本窗窗内新建 6 条告警（stale_code 3 条+散件处置链 3 条）全部当日收口，窗内生产面首次零尾账；越线告警消费出口（随 run 归档自动过期或按日聚合）仍无承接。
  - 证据：python 实测 pending 56 条构成：maintree_untracked_stray_first_sight（主树未跟踪散件首现 info 留痕）18、manual-intervention（人工介入告警）8、run_stall_budget_warning（单 run 停滞累计越线 warning）8、maintree_stray_wip_stale 7、token_budget 4、self_review_phantom_failure 3、inconclusive_loop 2、blocked_stuck/lane_stall_daily_budget/maintree_untracked_stray_stale/code_review_coverage_gap/code_fix_batch_discarded/review_429_storm 各 1；窗内新建 6 条（2026-12-22T00:59/03:05/13:02 stale_code 三条、12:25-12:33 散件处置链三条）实测 handled 全部=True，散件链对应处置 run admin-fenixd-1797942357 result=resolved（定性 agents/implementer.md 散件为 dsh web 会话改名工作流主树直改）。
  - 调查评估：在告警生命周期消费面暴露，重述 2026-12-22#可改进#1（部分好转：61→56，且窗内生产面首次零尾账）。已核实事实：56 条按 signal_type 逐类计数、窗内新建 6 条 handled 状态与处置 run 终态逐一度核。根因同前：多数存量条目底层问题已解或已翻页（untracked 首现 info 无终局出口、越线告警纯留痕无消费面、token_budget 无终态联动），联动闭合机制种子随保留清理蒸发后无重新登记；净降 5 条证明人工清账间歇发生但慢于老化。与存量关系：越线族 8 条与承接 spec evo-add-run-stall-budget-warning（越线告警本体交付件）tasks 全勾滞留活跃区的关系历窗已核、本窗无变化；窗内散件处置链 3 条全闭环是 admin 处置联动收口（admin-ops 域处置收尾 run 组联动）按设计工作的正面实证。结论：问题集中在存量而非新增面，一次人工批量清账加出口落地即可出清。
  - 建议：①人工按类别批量清账存量（越线 8 条注记指向对应 run、untracked info 注记目录已复位、manual-intervention 注记指向对应归档件）；②随接受批次重新登记「越线告警随 run 归档自动收口」「token_budget 与 spec 终态联动收口」「untracked info 终局出口」三个出口条目。

- **幻影成功分类缺口未修，3条自查告警挂满8天**
  - 自进化：问题不成立 / 建议不合理 / — 不需要
  - 影响：死于 API 错误的 run 被收尾链按 result 行存在记成 success 的分类缺口（幻影成功，污染失败统计）本窗零新例（6 run 全部正常终态、失败统计 0 与档案吻合）；但 3 条自省升级告警（self_review_phantom_failure，自省分类疑幻影失败信号）持续无人消费：两条 12-14 创建的已挂满 8 天（摘要「已登记 8 天」两条即此），1 条 12-19 创建的挂约 3.3 天。修复缺位下每次 429 收尾期复发都会再污染成功统计并新增老化告警。
  - 证据：告警台账实测该族 pending 恰 3 条：b489ffb7c39a 与 816e8e8ef6e4（均 2026-12-14T16:00Z 创建，分别指向 impl-add-iv-workstation-flavors-1797242412-a1 与 planner-judge-add-iv-workstation-flavors-1797243250-a1 两个 429 死亡 run）handled=False；485850584f（12-19T16:01Z，指向 planner-judge-add-dashboard-shell-first-loading-1797609757-a1）；窗内 6 run 全 success、零 429 死亡；git log 实测窗内 core/agent_runner/runner.py 唯一触及提交为改名 ac0f9dcfd（字符串替换不动逻辑）。
  - 调查评估：重述 2026-12-22#可改进#2（持续：告警龄期从 7 天到 8 天，本窗零复发属 provider 平静非防线生效）。已核实事实：三条告警台账状态与龄期、窗内零 429、收尾分类相关代码零改动（改名提交不触及逻辑）逐一度核。根因同既往十余窗结论：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 assistant 为 <synthetic>（CLI 断流合成占位消息）标记；自查信号按设计止于人工核对（负控豁免面正常），无人值守夜间人工核对滞后即老化。与存量关系：该修复在既往自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码；run-resilience 域失败分类能力页未覆盖 CLI 合成收尾形态。结论：确定性可修的小改，唯一推进路径是人工修码或人工清账。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed 或 partial」小改，使失败统计不依赖自查信号兜底；三条存量告警比照 12-02 批量清账先例核对后销账。

- **token_budget告警4条全指向已终态spec空挂，终态联动收口缺口持续**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：token 预算三档告警（cost-observability 域入库能力，按 spec 累计 input token 触发 80%/95% 档位提醒）4 条全部 pending 空挂，指向的三个 spec 均已终态（pushed）——narrow-review-fix-loop 的两条已挂约 4.8 天（摘要超龄提醒 2 条即此），add-iv-workstation-flavors 一条已挂约 8.4 天。复发敞口=每次 spec 消耗大预算后交付，档位告警都以「问题已终态、告警不灭」收尾。
  - 证据：告警台账实测该族 pending 恰 4 条：f77ce27a0d8b（12-14T14:18Z，spec add-iv-workstation-flavors 81.44M/100M 80% 档）、4025e2ab1835（12-18T05:01Z，spec narrow-review-fix-loop 94.13M 即 94%）与 ff23572208b8（12-18T05:10Z，同 spec 95.83M 即 96% 近满档）、7cd00c05d4f8（12-18T17:01Z，spec add-dashboard-shell-first-loading 88.09M）；三个 spec 均为既往 pushed 件、交付零损失，告警纯尾账。
  - 调查评估：重述 2026-12-21#可改进#2、2026-12-22#可改进#3（持续：告警零消费、龄期累积）。已核实事实：四条告警 id/created/预算数字与三个 spec 终态逐一度核。根因同前：token 预算档位告警按入库设计为「spec 级消耗提醒」，无「spec 终态迁移联动收口」出口——spec 已 pushed 后告警不核验关联对象终态，沿超期提醒循环空转。与存量关系：与「归档 spec 冻结告警不联动闭合」「散件链上悬置」同属「告警生命周期与终态无联动」家族，机制种子随保留清理蒸发后无重新登记。结论：一次联动小改加人工清账即可出清。
  - 建议：spec 终态迁移（pushed/归档/撤销）时联动收口其关联 token_budget 告警（或超期检查时核验关联 spec 已终态即静默闭合留痕）；四条存量告警人工清账（注记指向对应 spec 已交付）。

- **audit仲裁28条零消费约84天，体检复报auto-update六处简写锚点**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：知识体检（knowledge audit，对 spec/knowledge 规则冲突与过期项的周期巡检）的人工消费面零收敛：28 条 escalated 疑点零仲裁（最老 first_seen 2026-09-30，约 84 天），仲裁登记文件仍不存在；12-22 04:00 体检待人工涨至 66 条并新登记 daemon-runtime/auto-update.md 六处「锚点悬空」（知识页代码锚点指向不存在路径的登记行，本批系 status/audits/lock、check/apply/status 等行内斜杠简写被当路径）——锚点判定震荡再添一例，同形态 11-28 窗曾登记、12-13 至 12-15 窗曾判出清后又复报。
  - 证据：.fenix/knowledge_audit_findings.json（体检疑点台账）实测 54 条：escalated 28/suspected 6/exempt 20，escalated 最老 first_seen 2026-09-30；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）ls 实测不存在；12-22 04:00 成对提交 3e1c855b4（todo 新增 auto-update.md 六锚点行，diff 在档）与 60f809a90（体检留痕「修 0 / 转写 0 / 待人工 66 / 过 8」）；todo.md 行 1826（help-center.md 锚点悬空 docs/help，即 2026-12-20#知识真相源#1 对象）实测仍在档。
  - 调查评估：重述 2026-12-21#可改进#4、2026-12-22#可改进#5（持续+锚点复报新事实）。已核实事实：findings 计数与最老龄期、仲裁文件缺位、12-22 体检 diff 与留痕、help-center 行在档逐一度核；按体检 upsert 语义（发现集变化整行替换、页内发现清零整行摘除），行在档即最新轮体检仍发现。根因同前：仲裁与锚点修正只能由人工按指纹执行（框架仅负责聚合提醒与龄期计数），用户侧长期未执行，属人工闭环缺失非框架缺陷；auto-update 六锚与 12-15 窗 env/verify 复报同型，系体检判定对行内斜杠简写形态的震荡而非真路径悬空。与存量关系：体检与提醒机制按设计工作；判定收窄承接草稿随保留清理蒸发后无承接（12-21 窗结论）；窗内 add-knowledge-audit-run-at 交付的触发时点门属调度面，不触及消费面。结论：语义仲裁是主欠账（28 条约 84 天），锚点判定震荡需一次判据收窄；人工一次登记即可大头出清。
  - 建议：①人工一次性按 findings 台账 28 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后提醒即停；②随接受批次重建锚点判定收窄承接（行内斜杠简写不按路径核查），止住同形态逐窗复报。

- **接受闸门空转约18天，pending 20条decided_at全空**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目即复核判定值得立项的条目，等用户在 dashboard 设置页点同意才物化为 SPEC 的人工环节）连续约 18 天零接受（最近批次 12-05T01:44），pending 队列 20 条（上窗 27，降 7 系保留清理对冲非消费）、最老登记 2026-12-14T19:11Z（约 8.2 天）、decided_at 非空条目 0；越线告警出口、main 推送滞留、纯文本收敛试验等已实证机制缺口回到无承接状态。
  - 证据：.fenix/evolution/items.jsonl（自进化条目台账）python 实测 status=pending 恰 20 条、decided_at 非空 0 条、最老 created_at=2026-12-14T19:11Z；窗内 [fenix] spec: 物化提交零出现（12-22 提交均为交互会话交付、code-fix 台账修复批与体检留痕）；窗内两个自进化复核 run（evo-1797869202、evo-1797876619）正常收尾，复核管线健康。
  - 调查评估：重述 2026-12-21#可改进#3、2026-12-22#可改进#4（持续：空转约 17 天到约 18 天，队列 27→20 为清理对冲）。已核实事实：台账状态分布、decided_at 精确口径、最老条目、窗内零物化逐一度核。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；「保留清理出清旧条」与「复核净增」并行，方向仍是清理-增长对冲而非消费。与存量关系：机制种子蒸发后多条已实证缺口无落地路径（越线出口、推送滞留、收敛试验等）；保护件 evo-evolution-item-retention-pending-quota（pending 有界配额保护，已实现合回）的规则尚未入真相源生效链。结论：人工一次批量裁决即可出清队列并重建机制承接，持续空转纯因人工面未动作。
  - 建议：在 dashboard 设置页自进化页签对 20 条 pending 批量裁决（已被后续工作兑现或证伪的条目直接拒绝以免空转立项），或打开 self_evolution.auto_accept 根除排队；裁决时顺带重新登记越线告警出口、main 推送滞留、纯文本收敛试验等已蒸发机制缺口的承接条目。

## 2026-12-24

### 浪费
- **停滞第34窗回升至22.0分钟，code-fix单run越线如实落账**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：窗口内 6 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）1321.6 秒约 22.0 分钟纯墙钟等待，为三十四窗序列（…56.0→4.5→22.0）连续新低后的回升第一窗；其中 code-fix 台账修复 run 单 run 累计停滞 375.0 秒越过 300 秒越线。零失败零金额损失，8 个 run 全部成功收尾，损失面全在墙钟。
  - 证据：数据摘要第 6 节逐 run 行相加 98.0+375.0+292.1+162.5+196.0+198.0=1321.6 秒，与车道级日汇总三行相加 473.0+292.1+556.5=1321.6 秒双口径精确自洽；抽 6 个 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）逐项吻合：code-fix-1797959585（code-review 台账修复 run，修 10 条 fixed 9/skipped 1）stalls=1/98.0s/max=98.0s、code-fix-1797986035（同车道修 13 条 fixed 12/skipped 1）stalls=4/375.0s/max=115.7s、code-review-1797957087（夜间审查 run，97/97 全覆盖）stalls=4/292.1s/max=84.0s、evo-1797955941 stalls=1/162.5s、evo-1797964212 stalls=2/196.0s、evo-1798019062 stalls=2/198.0s；越线告警 604fb62a5c23（单 run API 停滞累计越线 warning）原文「code-fix-1797986035 累计停滞 375s 越线（占墙钟 41.6%，墙钟≈901s）」与档案终态行逐项吻合；全窗最长单轮 162.5 秒低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现（摘要升级告警 0 条与之吻合）；三车道日累计全部低于 30 分钟预算线、零车道预算告警。
  - 调查评估：在 code-review 台账修复批、夜间审查与自进化复核三车道暴露。已核实事实：合计按逐 run 行与车道日汇总双口径重算精确自洽，6 个停滞 run 档案终态行逐项吻合，越线告警落账与档案互证（12-16 窗登记的「超线未落账」漏拍形态本窗未复发）。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作且本窗越线告警面如实落账；出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 4.5 为序列最低、本窗 22.0 是回升第一窗，条件不成立。结论：回升第一窗留痕，零代码动作；自省 run 自身的 341.6 秒停滞另立条目（见可改进），不计入本条重复叙事。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升即按 run_metrics 的 model 字段出停滞-模型对照报告（本窗 6 run 均 glm-5.3-flash、字段齐备）；越线告警出口缺口见可改进条目一并处理。

### 可改进
- **幻影成功分类缺口未修，3条自查告警挂满9天**
  - 自进化：问题部分成立 / 建议不合理 / — 不需要
  - 影响：死于 429 限流（上游请求过量拒绝）的 run 被收尾链按 result 行存在记成 success 的分类缺口（幻影成功，污染失败统计）本窗零新例——8 个 run 全部正常终态、失败统计 0 与档案逐一吻合；但 3 条自省升级告警持续无人消费：两条 12-14 创建的已挂满 9 天（数据摘要「已登记 9 天」两条即此），1 条 12-19 创建的挂约 4 天。修复缺位下每次 429 收尾期复发都会再污染成功统计并新增老化告警。
  - 证据：告警台账实测该族 pending 恰 3 条：b489ffb7c39a 与 816e8e8ef6e4（self_review_phantom_failure，自省分类疑幻影失败信号，2026-12-14T16:00Z 创建，分别指向 impl-add-iv-workstation-flavors-1797242412-a1 与 planner-judge-add-iv-workstation-flavors-1797243250-a1 两个 429 死亡 run）handled=False 至窗末恰 9 天；485850584fff（12-19T16:01Z，指向 planner-judge-add-dashboard-shell-first-loading-1797609757-a1）挂约 4 天；窗内 8 run 全 success、零 429 死亡；git log 实测窗口内 core/agent_runner/runner.py 与 core/self_review.py 零提交（窗内唯一触及为更早的改名提交 ac0f9dcfd，字符串替换不动逻辑）。
  - 调查评估：重述 2026-12-23#可改进#3、2026-12-22#可改进#2（持续：告警龄期从 8 天到 9 天，本窗零复发属 provider 平静非防线生效）。已核实事实：三条告警台账状态与龄期、窗内零 429、收尾分类相关代码窗内零改动逐一度核。根因同既往十余窗结论：收尾分类以 result 行存在为主判据、不交叉核验 exit_code 与尾部 assistant 为 <synthetic>（CLI 断流合成占位消息）标记；自查信号按设计止于人工核对（负控豁免面正常），无人值守夜间人工核对滞后即老化。与存量关系：该修复在既往自进化复核中被判「建议不合理」，框架车道不自动承接，只能人工修码；run-resilience 域失败分类能力页未覆盖 CLI 合成收尾形态。结论：确定性可修的小改，唯一推进路径是人工修码或人工清账。
  - 建议：人工在收尾分类点补「exit_code≠0 且尾部 assistant 为 <synthetic> 时改记 failed 或 partial」小改，使失败统计不依赖自查信号兜底；三条存量告警比照 12-02 批量清账先例核对后销账。

- **自省run第三次自身越线，单轮停滞341.6秒占墙钟61.1%**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：每日自省 run 自身第三次停滞越线：review-2026-12-23（12-23 00:02 起跑的上一轮每日自省 run）35 轮里仅 1 轮 API 往返就停滞 341.6 秒、占其 559.5 秒墙钟的 61.1%，越线告警如实落账——继 12-11 窗 review-2026-12-10（49.3%）、12-21 窗 review-2026-12-21（60.9%）后第三例且两连窗超六成；provider 单轮长尾直接拖慢每日自省节拍，自省 run 已成越线告警的稳定产出源。
  - 证据：档案 .fenix/runs/archive/review-2026-12-23.jsonl 终态 run_metrics 实测 duration_s=559.5、turns=35、latency_stalls=1、latency_stall_total_seconds=341.642、latency_max=341.642、成本 4.87 美元、终态 success（result 行 end_turn）；告警 dfd898f7ee96（单 run API 停滞累计越线 warning）原文「run review-2026-12-23 累计停滞 342s 越线（占墙钟 61.1%，墙钟≈559s）」与档案逐项吻合；单轮 341.6 秒超 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）未触发属 success 豁免面（曾停滞但正常完成的 run 不升级，monitor-escalated-signal-negative-controls 修复的有意设计）；该 341.6 秒未进数据摘要第 6 节停滞聚合行（该面按 agent_type 车道归组、review run 不在其列），仅落告警面。
  - 调查评估：在每日自省车道暴露，为 2026-12-22#可改进#1 登记的自省自身越线第三例（恶化：占比 49.3%→60.9%→61.1% 两连窗过六成；且本例形态是单轮长尾一发命中——35 轮 run 的墙钟几乎被一次 341.6 秒往返吞掉，非多次累积）。已核实事实如上逐项核对。根因沿用停滞多假说并存口径（网关排队/长上下文/本地网络/provider 限流，既有留痕），不预设；自省 run 对单次长尾无任何缓解动作（单次停滞不构成失败，不触发受控重派）。与存量关系：12-22 窗建议「下窗观察自省 run 停滞占比是否持续过半」——本窗实测持续过半（第二连窗），纯观察已无增量信息；12-11 窗曾建议停滞出口按 model 字段做对照（历窗结论：出口试验条件自始未成立）。结论：量级为每窗约 6 分钟自省延迟加一条告警尾账，恶化趋势成立，值得给自省 run 定义最小缓解动作。
  - 建议：为每日自省 run 定义停滞缓解最小动作（如单轮 API 往返超 300 秒即受控中断重派一次，复用升级档受控重派的既有语义），或把自省触发时点错开 provider 高峰时段（自省 run 已有 audit_run_at 类时点门先例可参照）；越线告警 dfd898f7ee96 随告警出口落地一并出清。

- **token_budget告警4条全指向已终态spec空挂**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：token 预算三档告警（cost-observability 域入库能力，按 spec 累计 input token 触发 80%/95% 档位提醒）4 条全部 pending 空挂，指向的三个 spec 均已终态（pushed）、交付零损失——其中 narrow-review-fix-loop 的两条已挂 5 天 11 小时（数据摘要超龄提醒两条即此），add-iv-workstation-flavors 一条已挂约 9 天。复发敞口=每次 spec 消耗大预算后交付，档位告警都以「问题已终态、告警不灭」收尾。
  - 证据：告警台账实测该族 pending 恰 4 条：f77ce27a0d8b（12-14T14:18Z，spec add-iv-workstation-flavors 81.44M/100M 预算 80% 档）、4025e2ab1835（12-18T05:01Z，spec narrow-review-fix-loop 94.13M 即 94%）与 ff23572208b8（12-18T05:10Z，同 spec 95.83M 即 96% 近满档）、7cd00c05d4f8（12-18T17:01Z，spec add-dashboard-shell-first-loading 88.09M）；三个 spec 均为既往 pushed 件（历窗已核 STATE 终态，本窗台账零变化）。
  - 调查评估：重述 2026-12-23#可改进#4、2026-12-21#可改进#2（持续：告警零消费、龄期累积，两条进入超龄提醒循环）。已核实事实：四条告警 id 与预算数字逐一度核。根因同前：token 预算档位告警按入库设计为「spec 级消耗提醒」，无「spec 终态迁移联动收口」出口——spec 已 pushed 后告警不核验关联对象终态，沿超期提醒循环空转。与存量关系：与「归档 spec 冻结告警不联动闭合」「散件链上悬置」同属「告警生命周期与终态无联动」家族，机制种子随保留清理蒸发后无重新登记，本条是该家族 token_budget 触发面的存量空挂。结论：一次联动小改加人工清账即可出清。
  - 建议：spec 终态迁移（pushed/归档/撤销）时联动收口其关联 token_budget 告警（或在告警超期检查时核验关联 spec 已终态即静默闭合留痕）；四条存量告警人工清账（注记指向对应 spec 已交付）。

- **告警尾账56条持平，越线族涨至10条只进不出**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：告警台账（admin_alerts.json，daemon 运行期人工与自动信号的统一台账）未处理实测 56 条（与上窗持平）：越线 stall 族从 8 条涨至 10 条（本窗新增 2 条，其一为每日自省 run 自身），manual-intervention 8→7 净降 1，其余族原样；超龄提醒 7 条中展开 5 条为幻影 2 条满 9 天、散件处置未收口看护 1 条约 8 天、token_budget 2 条满 5.5 天。越线告警消费出口（随 run 归档自动收口或按日聚合）仍无承接，越线判据每窗必然落新条、只进不出。
  - 证据：python 实测 pending 56 条按 signal_type 构成：maintree_untracked_stray_first_sight（主树未跟踪散件首现 info 留痕）18、manual-intervention（人工介入告警）7、run_stall_budget_warning（单 run 停滞累计越线 warning）10、maintree_stray_wip_stale 7、token_budget 4、self_review_phantom_failure 3、inconclusive_loop 2、lane_stall_daily_budget 1、maintree_untracked_stray_stale 1、code_review_coverage_gap 1、code_fix_batch_discarded 1、review_429_storm 1；越线族本窗新增 604fb62a5c23（code-fix-1797986035 375s/占墙钟 41.6%）与 dfd898f7ee96（review-2026-12-23 342s/占墙钟 61.1%），各与对应 run 档案终态行逐项吻合。
  - 调查评估：重述 2026-12-23#可改进#2（总量持平+越线族恶化 8→10）。已核实事实：56 条按 signal_type 逐类计数、两条新增越线与档案互证、manual 净降 1 系人工清账对冲。根因同前：多数存量条目底层问题已解或已翻页（untracked info 无终局出口、越线纯留痕无消费面、token_budget 无终态联动、幻影靠人工核对），联动闭合机制种子随保留清理蒸发后无重新登记；越线族增长（复核/夜审/自省三车道均成稳定产出源）持续抵消人工清账。与存量关系：车道预算告警 94c50534054f（12-16 code-review 越线 info）仍挂，本窗三车道日累计低于预算线零新增；窗内新建告警面平静（零升级告警）。结论：问题集中在存量与越线族增长，一次人工批量清账加出口落地即可出清。
  - 建议：①人工按类别批量清账（越线 10 条注记指向对应 run、untracked info 注记目录已复位、幻影 3 条核对后销账、token_budget 4 条注记 spec 已交付）；②随接受批次重新登记「越线告警随 run 归档自动收口」「token_budget 与 spec 终态联动收口」「untracked info 终局出口」三个出口条目。

- **接受闸门空转约19天，pending 20条零消费**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目即复核判定值得立项的条目，等用户在 dashboard 设置页点同意才物化为 SPEC 的人工环节）连续约 19 天零接受（最近批次 12-05T01:44），pending 队列 20 条、最老 f008f82aacb7 登记 2026-12-14T19:11Z（约 8.9 天）、decided_at 非空条目 0——队列与最老时间戳与上窗逐字一致即零消费零清理；越线告警出口、main 推送滞留、纯文本收敛试验等已实证机制缺口回到无承接状态。
  - 证据：.fenix/evolution/items.jsonl（自进化条目台账）python 实测 status=pending 恰 20 条、最老 created_at=2026-12-14T19:11:19Z 与上窗记录逐字相同；窗内零接受零物化（12-23 提交均为台账修复批、ci 修复与体检留痕，无 spec 物化提交）；窗内两个自进化复核 run（evo-1797955941 复核 7 条立项 3、evo-1798019062 复核 3 条立项 1）正常收尾，复核管线健康且仍在净产新 pending；main 聚合推送本窗 rev-list 实测 0（窗内 24 个交付提交靠顺带推送出清，通道缺位本体未修）。
  - 调查评估：重述 2026-12-23#可改进#6、2026-12-22#可改进#4（持续：空转约 18 天到约 19 天，队列 20 条纹丝未动）。已核实事实如上。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；「保留清理出清旧条」与「复核净增」并行，方向仍是清理-增长对冲而非消费。与存量关系：机制种子蒸发后多条已实证缺口无落地路径——越线告警出口、main 聚合推送通道（本窗零滞留纯靠顺带推送属时机非修复，12-22 窗已核）、纯文本收敛试验承接等；保护件 evo-evolution-item-retention-pending-quota（pending 有界配额保护，已实现合回）的规则尚未入真相源生效链。结论：人工一次批量裁决即可出清队列并重建机制承接，持续空转纯因人工面未动作。
  - 建议：在 dashboard 设置页自进化页签对 20 条 pending 批量裁决（已被后续工作兑现或证伪的条目直接拒绝以免空转立项），或打开 self_evolution.auto_accept 根除排队；裁决时顺带重新登记越线告警出口、main 推送滞留、纯文本收敛试验等已蒸发机制缺口的承接条目。

- **audit仲裁29条零消费约84天，矛盾面净增1条**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，对 spec/knowledge 规则冲突与过期项的周期巡检）待人工仲裁疑点净增 1 条至 29 条 escalated 零消费（最老 first_seen 2026-09-30，todo 聚合口径最长龄期 84 天），仲裁登记文件仍不存在；12-22 与 12-23 两轮体检结果逐字一致「修 0 / 转写 0 / 待人工 66 / 过 8」，知识矛盾悬置欠账本体不动且面仍在扩大。
  - 证据：.fenix/knowledge_audit_findings.json（体检疑点台账）python 实测 escalated 29（上窗 28，+1）/exempt 20/suspected 5、escalated 最老 first_seen 2026-09-30；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）ls 实测不存在；窗末成对提交 6c1f14ff0（12-23 04:00 todo 聚合「29 条待人工仲裁（最长龄期 84 天）」）与 a5be80c95（体检留痕）落库；spec/knowledge/log.md 尾两轮体检「待人工 66」逐字一致。
  - 调查评估：重述 2026-12-23#可改进#5、2026-12-22#可改进#5（恶化：escalated 28→29 条，龄期 83→84 天）。已核实事实：findings 计数与最老龄期、仲裁文件缺位、体检日志序列、聚合提交逐一度核；12-23 04:00 体检零修复零转写、净增 1 条矛盾疑点。根因同前：仲裁只能由人工按指纹登记（框架仅负责聚合提醒、龄期计数与 disputed 页注记），用户侧长期未执行，属人工闭环缺失非框架缺陷。与存量关系：体检与提醒机制按设计工作（降频每周一拍已生效使提交噪音止住，欠账本体不因降频消解）；体检误报判据收窄承接草稿随保留清理蒸发后无承接（与接受闸门条目同卡点）。结论：人工一次按指纹登记即可大头出清，矛盾面仍在净增，第 85 天提醒已在途。
  - 建议：人工一次性按 findings 台账 29 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后提醒即停；锚点与矛盾行按 knowledge-atlas 域锚点目录级放行规则逐页核查销账。

- **复核run收尾删除分片被防线拦截重试，残留累积**
  - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
  - 影响：自进化复核 run 收尾清理分片目录的操作被删除禁令防线拦截后反复重试：本窗 3 个复核 run（evo-1797955941/evo-1797964212/evo-1798019062）收尾自述 rm -rf 与 python shutil.rmtree 连续 2-3 次被 PreToolUse hook 拦截（主树 run 删除禁令机械防线）后才放弃留痕，每 run 空耗 2-3 轮；.fenix/evolution/ 下 .parts 分片残留目录至少 5 个加 tmp 残留约 2.6MB 持续累积。
  - 证据：三 run 收尾自述逐一度核：evo-1797955941「删除分片目录的操作连续三次被 PreToolUse hook 拦截（rm -rf、python rmtree 均被拦）——这是环境侧对 .fenix/evolution 产物区的删除保护，我不再尝试绕过」、evo-1797964212「删除操作两次被环境 hook 拦截（rm -rf 与 python shutil.rmtree 均被阻）」、evo-1798019062「分片目录删除被权限 hook 连续拦截……如实留痕于此」；ls 实测 .fenix/evolution/ 下 out-evo-1790079811.json.parts、out-evo-1790361035.json.parts、out-evo-1790363139.json.parts、out-evo-1793723033.json.parts、out-evo-1797185527.json.parts.done 与 tmp-evo-1795882707 残留，该目录合计约 2.6MB。
  - 调查评估：在自进化复核车道三个 run 的收尾段暴露，为本窗新登记形态（近 3 日既有条目无此登记）。已核实事实：三 run 自述与拦截次数逐一度核，残留目录与体量实测。根因：删除禁令（self-evolution 域入库防线）与复核 run 收尾习惯冲突——run 把「清理中间产物」当默认收尾动作，提示词未声明「.fenix 产物区删除被防线禁止、分片目录保留由框架管理」，每次都现场试错 2-3 轮才接受。防线本身按设计工作（拦住即止、run 如实留痕、主产物完整不受影响）。与存量关系：残留管理面已有 merge_parts.py 与 .parts.done 标记语义在位，残留体量小（2.6MB）但随每次复核线性累积。结论：纯提示词告知缺口，一次模板修订即消除，复发敞口为每复核 run 2-3 轮无效尝试（本窗三例、同窗三连）。
  - 建议：在自进化复核 run 提示词（或产物契约节）补一句「.fenix 产物区删除被防线禁止：分片目录保留由框架管理，收尾勿尝试 rm/rmtree 清理」，消除逐 run 现场试错；存量 .parts 残留目录随框架侧清理节拍或下次相关交付顺带出清。

- **纯文本轮观察窗零命中，code-review连窗计数归零**
  - 自进化：问题不成立 / 建议合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗零命中：夜间审查 run 纯文本占比 7.2%、code-fix 台账修复两批 20.5% 与 44.6%（后者轮数 92<100 未过双条件线）、复核三 run 11.4%/18.7%/13.7%——code-review 车道 12-23 窗首窗命中（53.8%）后本窗连窗计数归零，每窗千轮级无工具调用轮的 token 空耗敞口暂歇；收敛试验承接仍缺。
  - 证据：8 个窗口 run 档案终态 run_metrics 逐一度核：code-review-1797957087 turns=499/text_turns=36（7.2%，97/97 全覆盖、发现 major 4/minor 6、成本 61.20 美元、零 429）、code-fix-1797959585 176/36（20.5%）、code-fix-1797986035 92/41（44.6% 且轮数不过百）、evo-1797955941 263/30（11.4%）、evo-1797964212 166/31（18.7%）、evo-1798019062 204/28（13.7%）、code-fix-1797961313 29/17、review-2026-12-23 35/20（轮数均不过百），无 run 过双条件线；输出纪律节在 agents/code-review.md 在位（历窗已排除提示词未装载假说）。
  - 调查评估：输出纪律观察线（2026-11-27 观察窗起）回访，对账 2026-12-23#可改进#1（其 code-review 首窗命中本窗归零）。已核实事实：全部 run 占比按档案终态行核对一致。止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降才转模型版本对照）计数归零；归因不预设（纪律节生效 vs 场景结构差异——本窗夜审为 97 文件窗口档非全仓档，与历窗命中窗的全仓档结构不同，两假说并存不裁决）。与存量关系：收敛试验/模型对照通道承接随保留清理蒸发后无重新登记（与接受闸门条目同卡点）；本窗夜审交付面健康。结论：正面信号留痕，零代码动作；承接缺失使下窗若构成连窗仍无落地路径。
  - 建议：按止损判据继续观察；下窗 code-review 若再现 ≥50% 命中构成连窗，先核实该 run 的 scope 结构（窗口档 vs 全仓档）再评估按 model 字段做模型版本对照；随接受批次重建收敛试验承接条目（原种子已蒸发）。

## 2026-12-25

### 浪费
- **停滞第35窗回落至19.0分钟，code-fix单run越线如实落账**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：本窗 4 个 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）1142.5 秒约 19.0 分钟纯墙钟等待，为停滞序列（…4.5→22.0→19.0）的回落窗；其中 code-review 台账修复 run 单 run 累计停滞 439.8 秒越过 300 秒越线。零失败零金额损失，5 个车道 run 全部成功收尾，损失面全在墙钟。
  - 证据：数据摘要第 6 节 api-stall 四行相加 439.8+292.3+192.2+218.2=1142.5 秒；抽 4 个 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）逐项吻合：code-fix-1798044317（code-review 台账修复 run，修 5 条 fixed 5）stalls=3/合计 439.8s/max=297.3s、evo-1798042504（自进化复核 run）stalls=2/292.3s、evo-1798049131 stalls=2/192.2s、evo-1798050032 stalls=2/218.2s；越线告警 07bf33e6b3a3（单 run API 停滞累计越线 warning）原文「code-fix-1798044317 累计停滞 440s 越线（占墙钟 46.4%，墙钟≈947s）」与档案逐项吻合；全窗最长单轮 297.3 秒贴 300 秒升级线下沿未破，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现（摘要升级告警 0 条与之吻合）；code-fix 与 evolution 两车道日累计均低于 30 分钟预算线、零车道预算告警。
  - 调查评估：在 code-review 台账修复批与自进化复核车道暴露。已核实事实：合计按聚合行相加重算，4 个停滞 run 档案终态行逐项吻合，越线告警落账与档案互证；窗内 provider 换道零出现，终态行无计量分段干扰（换道停滞漏报缺口本窗无复发面）；窗内两条 stale_code（daemon 持旧代码自愈）信号均已自动收口，无在飞 run 被杀。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 22.0 为回升第一窗、本窗 19.0 回落，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作且越线告警面如实落账。结论：回落留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升即按 run_metrics 的 model 字段出停滞-模型对照报告（本窗停滞 run 均 glm-5.3-flash、字段齐备）；越线告警出口缺口见可改进条目一并处理。

### 失误
- **code-fix批量提交heredoc错乱产2坏提交，run内自纠**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：台账修复 run 批量提交时一次嵌套 heredoc 解析错乱产生 2 个坏提交（提交信息污染、文件错配），在本 run 内对未推送的本地提交软回退重建自纠，零外部引用受影响；实损为一次重做与失误留痕，交付未损（5 条台账条目修复全绿、收尾验证 pytest 269 passed）。
  - 证据：run code-fix-1798044317 档案 result 行原文「备注：批量提交时一次嵌套 heredoc 解析错乱产生了 2 个坏提交（信息污染/文件错配），已在本 run 内对未推送的本地提交软回退重建，无外部引用受影响」；5 个修复提交 eea626b0c、c70f4b6a0、8e26b1802、81ba4aac0、46618e6ed（均 12-24 01:00「fix: 修复 code-review 台账条目（code-fix batch）」）已随 merge be9fd05cf（01:14）合回主树，5 条 items 清单与文件一一对应、工作区干净。
  - 调查评估：在 code-review 台账修复批（spec=code-review-fix）批量提交段暴露。已核实事实：收尾自述原文、5 个修复提交入库、merge 父链（be9fd05cf 第二父为 46618e6ed）逐一度核；坏提交发生在 worktree 分支的未推送段，软回退后主树历史零残留。根因：批量提交用嵌套 heredoc 组装提交信息，解析错乱——执行层一次性失误，run 内「提交后校验 git log 与 items 对应」的自检发现并自纠，未落到框架守卫拦截。与存量关系：code-fix-lane 域批循环与波次提交前定向校验门按设计工作（pytest 269 passed、esbuild 变换通过后才收尾）；本例是其自检契约兜住的一次性失误非守卫缺口。结论：一次性执行失误加 run 内自纠，零外部损失，留痕即可；教训指向 heredoc 嵌套这一惯性写法。
  - 建议：台账修复批的批量提交信息避开嵌套 heredoc（改用单层 -m 或文件载体），保持「提交后立即用 git log --stat 对账 items 清单」的自检习惯；无需立项。

### 可改进
- **自省run第4次自身越线56.5%，承接草稿已入队待接受**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：每日自省 run 第四次停滞越线：review-2026-12-24（12-24 00:03 起跑的上一轮自省 run）18 轮停滞 3 次、累计 326.3 秒占其 577.7 秒墙钟的 56.5%，越线告警如实落账——继 49.3%、60.9%、61.1% 后第四例且连续第三窗超五成；provider 单轮长尾持续拖慢自省节拍，自省 run 已成越线告警稳定产出源。
  - 证据：档案 .fenix/runs/archive/review-2026-12-24.jsonl 终态 run_metrics 实测 duration_s=577.7、turns=18、latency_stalls=3、latency_stall_total_seconds=326.3、latency_max=139.0、终态 success；告警 762eb236edbe（单 run API 停滞累计越线 warning，12-23T16:18Z 即本地 12-24 00:18）原文「run review-2026-12-24 累计停滞 326s 越线（占墙钟 56.5%，墙钟≈578s）」与档案逐项吻合；单轮最长 139.0 秒低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）未触发属 success 豁免面（曾停滞但正常完成的 run 不升级，有意设计）；该停滞不进数据摘要第 6 节车道聚合（review 不在车道归组列）。
  - 调查评估：在每日自省车道暴露，为 2026-12-24#可改进#2 的第四例（占比走势 49.3%→60.9%→61.1%→56.5%，连续三窗过五成）。已核实事实：档案终态行与告警原文逐项吻合；窗内 core/agent_runner/runner.py 与 core/self_review.py 零改动（窗内唯一 core 提交 2d87b3a6b 为停泊态补丁，触及 admin_monitor.py 与 pm_engine/engine.py）。根因沿用停滞多假说并存口径（网关排队/长上下文/本地网络/provider 限流），本窗无新增归因证据，不预设；自省 run 对长尾无缓解动作。与存量关系：上窗建议的「单轮超 300 秒受控中断重派或时点错峰」未落地；本窗自进化复核（evo-1798042504）已将该条目裁 worth_spec 并附 SPEC 草稿，以条目 ba8a4d007a38 登记 pending 队列（12-23T16:52Z，等接受闸门即用户在设置页点同意的人工环节），缺口首次有正式承接。结论：恶化趋势延续但承接在途，卡点在接受闸门。
  - 建议：在 dashboard 设置页自进化页签接受 ba8a4d007a38，落地自省 run 停滞缓解（单轮 API 往返超阈值受控中断重派一次，或自省触发时点错开 provider 高峰时段）；越线告警 762eb236edbe 随告警出口落地一并出清。

- **复核run收尾删除拦截连续第二窗三连发，承接草稿入队**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：自进化复核 run 收尾清理分片目录被删除禁令防线（主树 run 删除禁令机械防线）拦截的形态连续第二窗三连发：本窗 3 个复核 run（evo-1798042504、evo-1798049131、evo-1798050032）收尾分别以 1 种、3 种、4 种删除方式（rm -rf、python shutil.rmtree、逐文件删除等）被 PreToolUse hook 逐次拦截后才放弃留痕，每 run 空耗多轮；.fenix/evolution/ 下 .parts 分片残留目录 5 个加 tmp 残留约 2.6MB 原样累积。
  - 证据：三 run 收尾自述逐一度核：evo-1798042504「收尾删除 .json.parts 分片目录的操作被主树删除禁令防线拦截（即本 run 所核条目形态，防线按设计工作）」、evo-1798049131「分片目录删除被环境的 PreToolUse hook 连续拦截（rm -rf、Python shutil.rmtree、逐文件删除三种方式均被阻断）」、evo-1798050032「4 种删除方式均被 PreToolUse 钩子拦截」；ls 实测 .fenix/evolution/ 下 out-evo-*.json.parts×4、.parts.done×1 与 tmp-evo-1795882707 残留，清单与上窗逐字相同。
  - 调查评估：在自进化复核车道三个 run 的收尾段暴露，重述 2026-12-24#可改进#7（第二窗三连发：上窗 3 run 各 2-3 次拦截、本窗 3 run 各 1-4 种方式）。已核实事实：三 run 自述与拦截方式数逐一度核，残留清单与上窗相同（窗内零新增清理）。根因同上窗：删除禁令防线与复核 run 收尾习惯冲突，提示词未声明「.fenix 产物区删除被防线禁止、分片目录保留由框架管理」，逐 run 现场试空；防线本身按设计工作（拦住即止、主产物完整且校验通过）。与存量关系：本窗自进化复核（evo-1798042504）已将该条目裁 worth_spec 并附 SPEC 草稿，以条目 3c1d09e7d1f5 登记 pending 队列（12-23T16:52Z）；agents/ 模板窗内零改动（缺口本体未修）。结论：提示词告知缺口确定性可修，承接已入队，卡点在接受闸门。
  - 建议：在 dashboard 设置页自进化页签接受 3c1d09e7d1f5，落地「复核 run 提示词补产物区删除禁令声明」；存量 .parts 残留目录随该 SPEC 交付或框架侧清理节拍一并出清。

- **code-review窗口档纯文本55.4%再命中，承接仍缺**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗 1 个 run 命中：夜间审查窗口档顺延收尾 run code-review-1798043607（scheduled 周期审查窗 12-23 00:31 起跑后跨窗顺延，本段覆盖 10 文件、700.7 秒 267 轮）纯文本轮 148/267 占 55.4%——code-review 车道自 12-24 窗零命中归零后重新记首窗，每窗千轮级无工具调用轮的 token 空耗敞口延续。
  - 证据：档案终态 run_metrics 逐字段核对：turns=267/text_turns=148/duration_s=700.7/model=glm-5.3-flash、latency_stalls=0（深扫 max_gap=47.7s、中途 stderr=0）；manifest-code-review-1798043607.json（审查清单）实测 review_kind=scheduled、scope=window、window_start=2026-12-23T00:31、redispatch_of=None（窗口档本体非续审）；result 行自述 10 文件全覆盖、5 条准入发现；同窗其余 run 纯文本占比均低位（code-fix-1798044317 32/118=27.1%、三个 evo run 16.9%、10.7%、7.3%）。
  - 调查评估：在 code-review 车道 12-23 夜审窗口的顺延收尾段暴露，重述 2026-12-23#可改进#1 的观察面。已核实事实：占比、model、档位与窗口归属按档案加 manifest 双源核对一致；10 文件窗口档跑 267 轮偏高且纯文本无停滞伴生（stalls=0），排除「provider 长尾挤压出叙述」解释。止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降才转模型版本对照）不成立：12-23 窗首窗、12-24 窗零命中归零、本窗重新记首窗，连窗计数=1。根因未定、多假说并存（模型输出行为波动、窗口档收尾段批派发叙述形态差异），不预设。与存量关系：输出纪律节在 agents/code-review.md 在位（历窗已排除提示词未装载假说）；收敛试验与模型对照通道的承接条目已被保留清理蒸发后无重新登记（12-21 窗结论，本窗复核无变化）。结论：首窗留痕，零代码动作；承接缺失使下窗若构成连窗仍无落地路径。
  - 建议：按现行规则留痕观察；下窗 code-review 若再命中构成连窗，先核实该 run 的 scope 结构（窗口档与全仓档）再评估按 model 字段做模型版本对照；随接受批次重建收敛试验承接条目（原种子已蒸发）。

- **幻影3条告警挂满10天，本窗复核将核心定性裁为被证伪**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：三条自省升级告警（self_review_phantom_failure，自省分类疑幻影失败信号）持续无人消费：两条 12-14 创建的已挂满 10 天（数据摘要「已登记 9 天 24 小时」两条即此），1 条 12-19 创建的挂约 4 天；本窗零 429 死亡零新例。同时本窗自进化复核将该条目族的核心定性裁为被证伪——收尾链实为双重核验、重派 run 真实成功，定性存在正式争议，剩余可行动面收敛为告警清账。
  - 证据：告警台账实测该族 pending 恰 3 条：b489ffb7c39a 与 816e8e8ef6e4（均 2026-12-14T16:00Z 创建，分别指向 impl-add-iv-workstation-flavors-1797242412-a1 与 planner-judge-add-iv-workstation-flavors-1797243250-a1 两个 429 死亡 run）handled=False 至窗末恰 10.0 天；485850584fff（12-19T16:01Z）挂约 4 天；窗内 5 个车道 run 全 success、零 429 死亡；复核裁定出处：evo-1798042504 result 行原文「#3『幻影成功』核心定性被三重证据证伪（收尾链实为双重核验、重派 run 真实成功）」。
  - 调查评估：在历史收尾链遗留告警面暴露，重述 2026-12-24#可改进#1，并按「发现既有条目归因有误时以新证据显式更正」纪律登记本窗复核裁定（不回改历史原文）。已核实事实：三条告警台账状态与龄期、窗内零 429、复核裁定文本（run 档案 result 行在案）逐一度核；runner.py 与 self_review.py 窗内零改动。定性两面并存：历窗多窗档案形态（429 耗尽后 model 为 <synthetic> 的 CLI 断流占位消息、result 行存在、退出码非零、daemon 记 success）与本窗复核裁定（收尾链双重核验、重派真实成功）矛盾，本窗证据不足以裁决孰是，结论只写到「定性争议」层，不预设单方。与存量关系：该修复方向既往自进化复核已判「建议不合理」，框架车道不自动承接；复核证伪后修码路径更不成立。结论：告警尾账是确定性可行动面（三条指向的 run 均零成本或产物无损、核对即可销账），分类缺口定性待人工按复核证据终裁。
  - 建议：人工按复核裁定与历窗档案两面核对后清账三条告警（比照 12-02 批量清账先例，注记裁定出处）；若认可证伪结论，在复核产物或 run-resilience 域知识页留痕终裁依据，止住该族逐窗重述。

- **token_budget告警4条全指向已终态spec空挂**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：token 预算三档告警（cost-observability 域入库能力，按 spec 累计 input token 触发 80%/95% 档位提醒）4 条全部 pending 空挂，指向的三个 spec 均已终态（pushed）、交付零损失——add-iv-workstation-flavors 一条已挂约 10 天，narrow-review-fix-loop 两条已挂 6 天 11 小时（数据摘要超龄提醒两条即此），add-dashboard-shell-first-loading 一条约 5 天。复发敞口=每次 spec 消耗大预算后交付，档位告警都以「问题已终态、告警不灭」收尾。
  - 证据：告警台账实测该族 pending 恰 4 条：f77ce27a0d8b（12-14T14:18Z，add-iv-workstation-flavors 81.44M/100M 预算 80% 档）、4025e2ab1835（12-18T05:01Z，narrow-review-fix-loop 94.13M）与 ff23572208b8（12-18T05:10Z，同 spec 95.83M 95% 近满档）、7cd00c05d4f8（12-18T17:01Z，add-dashboard-shell-first-loading 88.09M）；三个 spec 均为既往 pushed 件（历窗已核 STATE 终态，本窗台账零变化）。
  - 调查评估：在 cost-observability 域预算告警的消费面暴露，重述 2026-12-24#可改进#3、2026-12-23#可改进#4（持续：告警零消费、龄期累积，两条进入超龄提醒循环）。已核实事实：四条告警 id 与预算数字逐一度核。根因同前：token 预算档位告警按入库设计为「spec 级消耗提醒」，无「spec 终态迁移联动收口」出口——spec 已 pushed 后告警不核验关联对象终态，沿超期提醒循环空转。与存量关系：与「归档 spec 冻结告警不联动闭合」「散件链上悬置」同属「告警生命周期与终态无联动」家族，机制种子随保留清理蒸发后无重新登记。结论：一次联动小改加人工清账即可出清。
  - 建议：spec 终态迁移（pushed、归档、撤销）时联动收口其关联 token_budget 告警（或在告警超期检查时核验关联 spec 已终态即静默闭合留痕）；四条存量告警人工清账（注记指向对应 spec 已交付）。

- **告警尾账56条持平，越线族涨至12条只进不出**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：告警台账（admin_alerts.json，daemon 运行期人工与自动信号的统一台账）未处理实测 56 条（与上窗持平）：越线 stall 族从 10 条涨至 12 条（本窗新增 2 条：自省 run 与台账修复 run 各一条），manual-intervention（人工介入告警）从 8 条净降到 5 条系人工清账对冲，其余族原样。越线告警消费出口（随 run 归档自动收口或按日聚合）仍无承接，越线判据每窗必然落新条、只进不出。
  - 证据：python 实测 pending 56 条按 signal_type 构成：maintree_untracked_stray_first_sight（主树未跟踪散件首现 info 留痕）18、run_stall_budget_warning（单 run 停滞累计越线 warning）12、maintree_stray_wip_stale（主树 tracked 散件滞留盘点信号族）7、manual-intervention 5、token_budget 4、self_review_phantom_failure 3、inconclusive_loop（验证失败豁免握手停车信号）2、lane_stall_daily_budget 1、maintree_untracked_stray_stale 1、code_review_coverage_gap（审查覆盖缺口信号）1、code_fix_batch_discarded（修复批弃件留证信号）1、review_429_storm 1；越线族本窗新增 762eb236edbe（review-2026-12-24 停滞 326s）与 07bf33e6b3a3（code-fix-1798044317 停滞 440s），各与对应 run 档案终态行逐项吻合；窗内另新建 stale_code 2 条均已自动收口（handled=True）。
  - 调查评估：在告警生命周期消费面暴露，重述 2026-12-24#可改进#4（总量持平、越线族恶化 10→12）。已核实事实：56 条按 signal_type 逐类计数、两条新增越线与档案互证、manual 净降 3 系人工清账对冲。根因同前：多数存量条目底层问题已解或已翻页（untracked info 无终局出口、越线纯留痕无消费面、token_budget 无终态联动、幻影定性待终裁），联动闭合机制种子随保留清理蒸发后无重新登记；越线族增长（复核、夜审、自省、code-fix 多车道均成稳定产出源）持续抵消人工清账。与存量关系：窗内新建告警面除 2 条越线外全部按设计当日收口，生产面健康；问题集中在存量与越线族增长。结论：一次人工批量清账加出口落地即可出清。
  - 建议：①人工按类别批量清账（越线 12 条注记指向对应 run、untracked info 注记目录已复位、幻影 3 条按复核裁定核对后销账、token_budget 4 条注记 spec 已交付）；②随接受批次重新登记「越线告警随 run 归档自动收口」「token_budget 与 spec 终态联动收口」「untracked info 终局出口」三个出口条目。

- **接受闸门空转约20天，净产8条承接草稿入队**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目即复核判定值得立项的条目，等用户在 dashboard 设置页点同意才物化为 SPEC 的人工环节）连续约 20 天零接受（最近批次 12-05T01:44），pending 队列 21 条、最老登记 12-18T18:24Z（约 6.2 天）、decided_at 非空条目 0；本窗复核净产 8 条 worth_spec 全部入队滞留（本仓自省条目承接 2 条加跨项目立项 6 条），多条机制缺口的落地继续被同一人工卡点阻塞。
  - 证据：.fenix/evolution/items.jsonl（自进化条目台账）python 实测 status=pending 恰 21 条（按登记日分布 12-18 两、12-19 一、12-20 三、12-21 两、12-22 五、12-23 八）、decided_at 非空 0 条；本窗新增：3c1d09e7d1f5（复核删除拦截承接）与 ba8a4d007a38（自省越线承接）登记 12-23T16:52Z，12-23T18:50Z 同批 5 条跨项目立项（含 704f98465241 修复预算停泊态重入）加 9a250a344360（arbiter 条目 10:06Z）；窗内零 spec 物化提交（12-24 提交均为台账修复批、停泊补丁与体检留痕）。
  - 调查评估：在自进化条目接受闸门暴露，重述 2026-12-24#可改进#5、2026-12-23#可改进#6（持续：空转约 19 天到约 20 天，队列 20→21 为清理与净增对冲）。已核实事实：pending 计数与日期分布、decided_at 精确口径、本窗 8 条新增登记逐一度核。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；「保留清理出清旧条（12-14 至 12-17 批已出清，最老龄期从约 8.9 天缩到约 6.2 天）」与「复核净增」并行，方向仍是清理-增长对冲而非消费。与存量关系：新入队的 704f98465241（修复预算停泊态被自动重入整轮重验）已被交互会话补丁 2d87b3a6b（12-24 06:42「停泊态接入 stuck 检测与 blocker auto-recovery 豁免」）修复兑现——提交自述「todo 已立项派发前置拦截，本补丁是其最小先行收口」，该条目裁决时应直接拒绝以免空转立项；保护件 evo-evolution-item-retention-pending-quota（pending 有界配额保护）的规则尚未入真相源生效链。结论：一次批量裁决可同时解锁自省越线缓解、删除拦截告知等多条机制线，持续空转纯因人工面未动作。
  - 建议：在 dashboard 设置页自进化页签对 21 条 pending 批量裁决（优先放行 ba8a4d007a38 与 3c1d09e7d1f5 两条本仓承接；704f98465241 已被 2d87b3a6b 兑现应直接拒绝），或打开 self_evolution.auto_accept 根除排队。

- **audit仲裁29条零消费约85天，待人工微降1条**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，对 spec/knowledge 规则冲突与过期项的周期巡检）待人工仲裁疑点 29 条 escalated（contradiction 知识页互斥 28 加 duplicate 1）零消费持续，最老 first_seen 2026-09-30 约 86 天（todo 聚合口径 84 天为 12-23 拍数字），仲裁登记文件仍不存在；12-24 体检待人工总量从 66 微降到 65（非仲裁类条目摘除 1 条），escalated 面持平，知识矛盾悬置欠账本体不动。
  - 证据：.fenix/knowledge_audit_findings.json（体检疑点台账，键为指纹）python 实测 escalated 29、exempt 20、suspected 5，escalated 最老 first_seen 2026-09-30；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）ls 实测不存在；spec/knowledge/log.md 尾行「12-24 04:00 audit 体检（修 0 / 转写 0 / 待人工 65 / 过 8）」（上一轮为 66）；todo.md 第 4 行聚合提醒仍为「29 条待人工仲裁（最长龄期 84 天）……已降频为每周一拍、欠账仍在」。
  - 调查评估：在知识体检的人工消费面暴露，重述 2026-12-24#可改进#6、2026-12-23#可改进#5（持续：escalated 29 条持平，todo 口径龄期 84 天到 85 天）。已核实事实：findings 状态分布与最老龄期、仲裁文件缺位、体检日志序列逐一度核；12-24 体检零修复零转写、待人工总量降 1 系非仲裁类条目摘除，不构成仲裁欠账进展。根因同前：仲裁只能由人工按指纹登记（框架仅负责聚合提醒、龄期计数与 disputed 页注记），用户侧长期未执行，属人工闭环缺失非框架缺陷；降频提醒（每周一拍，下一拍约 12-30）已使提交噪音止住，欠账本体不因降频消解。与存量关系：体检与提醒机制按设计工作；体检误报判据收窄承接草稿随保留清理蒸发后无承接。结论：人工一次按指纹登记即可大头出清。
  - 建议：人工一次性按 findings 台账 29 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后提醒即停。

- **main聚合推送缺位再现，8提交滞留17至23小时**
  - 自进化：问题部分成立 / 建议部分合理 / — 不需要
  - 影响：本地 main 领先远端 origin/main 8 个提交（12-24 01:00 至 06:42 的台账修复批 merge、停泊态补丁与体检留痕），滞留至今约 17 至 23 小时未上 GitHub——这批交付为单机孤本，备份缺失风险随滞留时长累积；通道缺位本体未修，上窗末存量曾出清至 0，新批再滞留属「滞留-顺带出清」循环继续。
  - 证据：git rev-list --count origin/main..main 实测 8；明细为 eea626b0c、c70f4b6a0、8e26b1802、81ba4aac0、46618e6ed 五个台账修复提交（12-24 01:00）加 merge be9fd05cf（01:14）加体检留痕 bebdd4cef（04:00）加停泊补丁 2d87b3a6b（06:42），至窗末最老滞留约 23 小时；窗内 daemon 日志零本仓推送尝试记录。
  - 调查评估：在 main 聚合提交推送面暴露，重述 2026-12-22#可改进#7（部分好转后新批再滞留）。已核实事实：领先数与 8 提交明细、时间跨度逐一度核。根因同前：main 聚合提交无常规推送通道——spec 终态推送只在该 spec 终态流转时发生一次（code-review-fix 早已终态），todo 写后推送只覆盖 todo 相关提交，已终态 spec 的后续 merge 与框架自动提交（台账修复批、停泊补丁、体检留痕）无触发面。与存量关系：唯一承接种子（推送滞留告警）已被保留清理蒸发后无重新登记，与接受闸门条目同卡点；人工一次 git push 即可即时出清存量。结论：功能零损失、备份单点风险窗口约一天，机制面待重建承接。
  - 建议：短期人工 git push 一次出清 8 提交存量；随接受批次重新登记「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」承接条目。

## 2026-12-26

### 浪费
- **停滞第36窗回落至3.5分钟，离群复核run属工作量驱动**
  - 自进化：问题不成立 / 建议合理 / — 不需要
  - 影响：本窗 3 个自进化复核 run 累计 API 停滞（单轮 API 往返等待超 60 秒的记账段）212.9 秒约 3.5 分钟纯墙钟等待，为停滞序列（…56.0→4.5→22.0→19.0→3.5）连续第二窗回落、逼近序列最低（12-23 窗 4.5 分钟）；零失败零金额损失，唯一初筛离群 run 经查为工作量驱动的合法离群非浪费。
  - 证据：数据摘要第 6 节车道级日汇总单行 evolution total=212.9s runs=3 max=76.0s（远低于 30 分钟预算线）；三个 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）逐项吻合：evo-1798128694（自进化复核 run）stalls=1/76.0s、evo-1798135610 stalls=1/71.8s、evo-1798136212 stalls=1/65.1s；全窗最长单轮 76.0 秒远低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）窗内零出现；初筛离群行 evo-1798128694 cost 18.49 美元（组中位 5.19）、duration 1415.7 秒（组中位 469.6），其终态 turns=418、Agent 子代理 15 次、Bash 351 次，result 自述复核 11 条全部 worth_spec=false 并产出两处历窗归因纠错。另核实窗内零 provider 换道（末次 provider switched 停在 12-18T17:53Z）、零 daemon 重启（末次 Shutting down 停在 12-23T22:44Z）；review-2026-12-25（每日自省 run）自身停滞 2 次 166.0 秒低于 300 秒累计线、无新越线告警。
  - 调查评估：在自进化复核车道暴露。已核实事实：三 run 终态行与摘要逐项吻合；离群 run 的高成本高时长来自对 12-25 自省 11 条条目的深度取证（15 路子代理回源加 351 次 Bash），并修正历窗两处失准归因（manual-intervention 净降实为台账容量裁剪、承接种子仍在 pending 队列），属工作量驱动的合法离群非浪费。停滞根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：19.0→3.5 连续回落，条件不成立。与存量关系：检测、记账与车道日预算三层（evo-add-lane-stall-daily-budget-accounting，已归档入库）按设计工作。结论：有利走势留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升即按 run_metrics 的 model 字段出停滞-模型对照报告（本窗 3 run 均 glm-5.3-flash、字段齐备）。

### 失误
- （当日无）

### 可改进
- **纯文本轮观察窗零命中，夜审顺延段44.1%贴线未过**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗零命中：唯一车道 run code-review-1798129831（12-24 夜审窗口档跨窗顺延收尾段，7 文件 102 轮）纯文本 45/102 占 44.1%，未过双条件线——code-review 车道自 12-25 窗首窗命中（55.4%）后连窗计数归零，每窗千轮级无工具调用轮的 token 空耗敞口暂歇。
  - 证据：code-review-1798129831 终态 run_metrics turns=102/text_turns=45/duration_s=426.8/model=glm-5.3-flash、latency_stalls=0（单轮最长 51.2 秒）；manifest-code-review-1798129831.json（审查清单）实测 scope=window、review_kind=scheduled、window_start=2026-12-24T00:33、redispatch_of=None（窗口档本体非续审）；三个复核 run 终态行纯文本占比 36/418（8.6%）、17/108（15.7%）、28/141（19.9%）全部低位。
  - 调查评估：在 code-review 车道 12-24 夜审窗口的顺延收尾段暴露，为输出纪律观察线（2026-11-27 观察窗起）回访，对账 2026-12-25#可改进#3（其首窗命中本窗归零）。已核实事实：占比、model、档位与窗口归属按档案加 manifest 双源核对一致；该 run 交付面健康（result 自述累计 100+ 条历史发现均有对应修复提交或 [fenix-ignore] 裁决在案、本轮零新达准入线缺陷）。止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降才转模型版本对照）计数归零；根因不预设（纪律节生效 vs 窗口档收尾段形态差异，两假说并存）。与存量关系：输出纪律节在 agents/code-review.md 在位（历窗已排除提示词未装载假说）；收敛试验承接条目 13671e92aead 实测 pending 在队（历窗「种子蒸发无承接」的说法经本窗 evo 复核更正为在队）。结论：正面信号留痕，零代码动作。
  - 建议：按止损判据继续观察；下窗 code-review 若再现 ≥50% 命中构成连窗，先核实该 run 的 scope 结构（窗口档 vs 全仓档）再评估按 model 字段做模型版本对照；承接落地路径为接受闸门放行 13671e92aead。

- **幻影3条告警挂满11天，定性争议待人工终裁**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：三条自省升级告警（self_review_phantom_failure，自省分类疑幻影失败信号）持续无人消费：两条 12-14 创建的已挂满 11 天（数据摘要「已登记 11 天」两条即此），1 条 12-19 创建的挂约 6 天；本窗零 429 死亡零新例。修复缺位下每次 429 收尾期复发都会再污染成功统计并新增老化告警。
  - 证据：告警台账实测该族 pending 恰 3 条：告警 b489ffb7c39a 与 816e8e8ef6e4（均 2026-12-14T16:00Z 创建，分别指向 impl-add-iv-workstation-flavors-1797242412-a1 与 planner-judge-add-iv-workstation-flavors-1797243250-a1 两个 429 死亡 run）handled=False 至窗末恰 11.0 天；告警 485850584fff（12-19T16:01Z，指向 planner-judge-add-dashboard-shell-first-loading-1797609757-a1）挂约 6.0 天；窗内 4 个车道 run 全 success、零 429 死亡；core/agent_runner/runner.py 与 core/self_review.py 窗内零提交。
  - 调查评估：在历史收尾链遗留告警面暴露，重述 2026-12-25#可改进#4（持续：告警龄期从 10 天到 11 天，本窗零复发属 provider 平静非防线生效）。已核实事实：三条告警台账状态与龄期、窗内零 429 事件逐一度核。定性两面并存：历窗多窗档案形态（429 耗尽后尾部 model 为 <synthetic> 的 CLI 断流占位消息、result 行存在、退出码非零、daemon 记 success）与 12-25 窗 evo 复核裁定（evo-1798042504 result 行：收尾链实为双重核验、重派 run 真实成功）矛盾，本窗证据不足以裁决孰是，结论停在「定性争议」层。与存量关系：修码方向既往自进化复核已判「建议不合理」，框架车道不自动承接；本窗 evo 复核对 12-25 自省该条目亦裁 worth_spec=false（人工清账面非框架缺陷）。结论：告警尾账是确定性可行动面，分类缺口定性待人工终裁。
  - 建议：人工按复核裁定（evo-1798042504 result 行在案）与历窗档案两面核对后清账三条告警（比照 12-02 批量清账先例，注记裁定出处）；若认可证伪结论，在 run-resilience 域知识页留痕终裁依据，止住该族逐窗重述。

- **token_budget告警4条空挂指向已终态spec**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：token 预算三档告警（cost-observability 域入库能力，按 spec 累计 input token 触发 80%/95% 档位提醒）4 条全部 pending 空挂，指向的三个 spec 均已终态（pushed）、交付零损失——narrow-review-fix-loop 两条已挂 7 天 11 小时（数据摘要超龄提醒两条即此），add-iv-workstation-flavors 一条约 11 天，add-dashboard-shell-first-loading 一条约 7 天，复发敞口为每次 spec 大预算交付后档位告警都以「问题已终态、告警不灭」收尾。
  - 证据：告警台账实测该族 pending 恰 4 条：告警 f77ce27a0d8b（12-14T14:18Z，add-iv-workstation-flavors 累计 81.44M/100M 预算 80% 档）、4025e2ab1835（12-18T05:01Z，narrow-review-fix-loop 94.13M 即 94%）与 ff23572208b8（12-18T05:10Z，同 spec 95.83M 即 96% 近满档）、7cd00c05d4f8（12-18T17:01Z，add-dashboard-shell-first-loading 88.09M）；三个 spec 均为既往 pushed 件（历窗已核 STATE 终态，本窗台账零变化）。
  - 调查评估：在 cost-observability 域预算告警的消费面暴露，重述 2026-12-25#可改进#5、2026-12-24#可改进#3（持续：告警零消费、龄期累积，两条进入超龄提醒循环）。已核实事实：四条告警 id/created/预算数字与龄期逐一度核。根因同前：token 预算档位告警按入库设计为「spec 级消耗提醒」，无「spec 终态迁移联动收口」出口——spec 已 pushed 后告警不核验关联对象终态，沿超期提醒循环空转。与存量关系：与「归档 spec 冻结告警不联动闭合」同属「告警生命周期与终态无联动」家族；出口承接并不缺——条目 60572d9d420a 与 a70fe74074b4（token_budget 出口承接）实测 pending 在队，历窗「种子蒸发后无重新登记」的说法经本窗 evo 复核更正，缺口落地唯一卡点是接受闸门。结论：一次联动小改加人工清账即可出清。
  - 建议：在 dashboard 设置页自进化页签接受 token_budget 出口承接条目（60572d9d420a、a70fe74074b4）落地「spec 终态迁移联动收口或超期检查核验终态即静默闭合」；四条存量告警随出口落地或人工清账（注记指向对应 spec 已交付）。

- **告警尾账56条持平7条超龄，manual净降实为容量裁剪**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：告警台账（admin_alerts.json，daemon 运行期人工与自动信号的统一台账）未处理实测 56 条与上窗持平，超龄升级提醒 7 条全部无人消费：幻影自查 2 条满 11 天、散件 WIP 升级 1 条约 10 天、token_budget 2 条满 7 天 11 小时、另 2 条未逐条展开；窗内零新建告警（数据摘要「窗口内无 admin 记录」）、零清账动作。另按本窗 evo 复核更正一处历窗归因。
  - 证据：python 实测 pending 56 条按 signal_type 构成：maintree_untracked_stray_first_sight（主树未跟踪散件首现 info 留痕）18、run_stall_budget_warning（单 run 停滞累计越线 warning）12、maintree_stray_wip_stale（主树 tracked 散件滞留盘点信号族）7、manual-intervention（人工介入告警）5、token_budget 4、self_review_phantom_failure 3、inconclusive_loop 2、lane_stall_daily_budget/code_review_coverage_gap/code_fix_batch_discarded/review_429_storm/maintree_untracked_stray_stale 各 1；更正证据：evo-1798128694 复核结论原文「manual-intervention 8→5 实为 MAX_RECORDS=150 容量裁剪而非人工清账」，告警台账总量恰 150 条与该上限吻合。
  - 调查评估：在告警生命周期消费面暴露，重述 2026-12-25#可改进#6、2026-12-23#可改进#2（持续），并按更正纪律登记：12-25 窗条目「manual-intervention 从 8 条净降到 5 条系人工清账对冲」归因有误——实为台账 MAX_RECORDS=150 容量裁剪挤出最旧条目（不回改历史原文）。已核实事实：56 条构成、7 条超龄、窗内零新建零清账、容量裁剪证据逐一度核。根因同前：多数存量条目底层问题已解或已翻页（untracked info 无终局出口、越线纯留痕无消费面、token_budget 无终态联动、幻影定性待终裁、manual-intervention 5 条指向的 add-payload-authoring SPEC 已于 12-16 归档），联动闭合机制小改未落地。与存量关系：三个告警出口承接已逐字在 pending 队列（条目 b6c9c39d80c9 的 SPEC 草稿载越线随 run 归档收口、token_budget 终态联动、untracked info 终局出口，本窗 evo 复核核实「三个出口逐字在案」），落地卡点统一在接受闸门。结论：一次人工批量清账加接受批次放行即可出清。
  - 建议：①人工按类别批量清账（越线 12 条注记指向对应 run、untracked info 注记目录已复位、幻影 3 条按定性裁定核对后销账、token_budget 4 条注记 spec 已交付、manual-intervention 5 条注记指向 add-payload-authoring 归档件）；②随接受批次放行告警出口承接条目 b6c9c39d80c9。

- **接受闸门空转约21天，窗内复核15条零净产**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目即复核判定值得立项的条目，等用户在 dashboard 设置页点同意才物化为 SPEC 的人工环节）连续约 21 天零接受（最近批次 12-05T01:44），pending 队列 21 条、decided_at 非空条目 0、最老登记约 6.9 天；本窗 3 个复核 run 消费 15 条条目（12-25 自省 11 条加跨项目 4 条）全部裁 worth_spec=false 落 analyzed，队列零净增——多条机制缺口的落地继续被同一人工卡点阻塞。
  - 证据：.fenix/evolution/items.jsonl（自进化条目台账）python 实测 status=pending 恰 21 条、decided_at 非空 0 条、drafts 目录 21 个、最老 19cecf59a55f（超龄催办台账逐轮重复核查条目）登记约 165.7 小时；本窗登记的 15 条（2026-12-24T16:35:10Z 批 11 条与 18:14/18:24Z 批 4 条）实测 status 全部 analyzed；evo-1798128694 result 自述「11 条全部 worth_spec=false，无 SPEC 草稿」并载各条对应既有 pending 承接（自省越线→ba8a4d007a38、删除拦截→3c1d09e7d1f5、纯文本收敛→13671e92aead、token_budget→a70fe74074b4+60572d9d420a、告警尾账出口→b6c9c39d80c9）。
  - 调查评估：在自进化条目接受闸门暴露，重述 2026-12-25#可改进#7、2026-12-24#可改进#5（持续：空转约 20 天到约 21 天，队列 21 条持平）。已核实事实如上。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；复核管线本窗工作正常且质量良好（对 12-25 自省 11 条逐条裁决并修正两处历窗失准归因），仅人工出口停摆。与存量关系：本窗 evo 复核另核实 pending 有界配额保护规则（evo-evolution-item-retention-pending-quota）已入真相源与代码生效链，更正历窗「保护规则未入生效链」的说法；并按更正纪律确认历窗「承接种子蒸发后无重新登记」的说法与 items.jsonl 现状矛盾——三个出口承接与两条机制承接均逐字在队。结论：一次批量裁决可同时解锁越线出口、token_budget 出口、纯文本收敛、删除拦截告知、自省越线缓解五条机制线，持续空转纯因人工面未动作。
  - 建议：在 dashboard 设置页自进化页签对 21 条 pending 批量裁决（优先放行 ba8a4d007a38、3c1d09e7d1f5、13671e92aead、a70fe74074b4、60572d9d420a、b6c9c39d80c9 六条机制承接），或打开 self_evolution.auto_accept 根除排队；已被后续工作兑现或证伪的条目裁决时直接拒绝以免空转立项。

- **audit仲裁29条零消费约87天，仲裁文件仍未创建**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，对 spec/knowledge 规则冲突与过期项的周期巡检）待人工仲裁疑点 29 条 escalated（contradiction 知识页互斥 28 加 duplicate 1）零消费持续，最老 first_seen 2026-09-30 约 87 天，仲裁登记文件仍不存在；todo 聚合提醒停留在 84 天版（已降频为每周一拍，下一拍约 12-30），知识矛盾悬置欠账本体不动。
  - 证据：.fenix/knowledge_audit_findings.json（体检疑点台账，键为指纹）python 实测 escalated 29/exempt 20/suspected 5，escalated 最老 first_seen=2026-09-30；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费）ls 实测不存在；todo.md 第 4 行聚合提醒仍为「29 条待人工仲裁（最长龄期 84 天）……已降频为每周一拍、欠账仍在」；窗内体检留痕提交 2f3c4b1e2（12-25 04:02 [fenix] knowledge: log audit 体检留痕）。
  - 调查评估：在知识体检的人工消费面暴露，重述 2026-12-25#可改进#8、2026-12-24#可改进#6（持续：escalated 29 条持平，todo 口径龄期 84 天为 12-23 拍数字，实际最老约 87 天）。已核实事实：findings 状态分布与最老龄期、仲裁文件缺位、todo 行在档逐一度核。根因同前：仲裁只能由人工按指纹登记（框架仅负责聚合提醒、龄期计数与 disputed 页注记），用户侧长期未执行，属人工闭环缺失非框架缺陷；降频提醒（每周一拍）已使提交噪音止住，欠账本体不因降频消解。与存量关系：体检与提醒机制按设计工作。结论：人工一次按指纹登记即可大头出清。
  - 建议：人工一次性按 findings 台账 29 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后提醒即停。

- **复核run删除拦截第三窗再现，两run命中**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：自进化复核 run 收尾清理分片目录被删除禁令防线（主树 run 删除禁令机械防线，PreToolUse hook）拦截的形态连续第三窗出现：本窗 3 个复核 run 中 2 个（evo-1798128694、evo-1798136212）收尾删除被拦截后放弃留痕，各空耗数轮尝试；分片目录保留由框架收尾兜底清理，主产物完整无损失，纯空耗轮次代价。
  - 证据：两 run result 原文：evo-1798128694「删除分片目录被删除禁令防线（PreToolUse hook）拦截……分片目录保留由框架收尾兜底清理（maintenance_runs.py 的 _delete_evolution_parts_dir），不再尝试其他删除方式」；evo-1798136212「…连续被 hook 拦截（对 .fenix/evolution/ 下路径的删除保护），分片目录 out-evo-1798136212.json.parts/ 已保留，不影响已完整并入并通过 json.tool 校验的最终产物」；承接条目 3c1d09e7d1f5（复核 run 提示词补产物区删除禁令声明）实测 pending。
  - 调查评估：在自进化复核车道收尾段暴露，重述 2026-12-25#可改进#2、2026-12-24#可改进#7（持续：第三窗，命中面 3/3→3/3→2/3）。已核实事实：两 run result 原文逐一度核。根因同前：删除禁令防线与复核 run 收尾习惯冲突，提示词未声明「.fenix 产物区删除被防线禁止、分片目录保留由框架管理」，逐 run 现场试错；防线本身按设计工作（拦住即止、主产物完整），且本窗核实框架已有收尾兜底清理面（maintenance_runs.py 的 _delete_evolution_parts_dir），残留非无限累积。与存量关系：承接已入队（3c1d09e7d1f5，12-24 窗登记），卡点在接受闸门。结论：提示词告知缺口确定性可修，承接在途。
  - 建议：在 dashboard 设置页自进化页签接受 3c1d09e7d1f5，落地「复核 run 提示词补产物区删除禁令声明」；存量 .parts 残留随框架兜底清理节拍出清。

- **main推送8提交已出清，体检留痕1提交再滞留20小时**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：本地 main 领先远端 origin/main 仅 1 个提交（12-25 04:02 的体检留痕），滞留约 20 小时未上远端——上窗点名的 8 提交批已被 12-25 00:10 的 todo 写后推送顺带出清；通道缺位本体未修，体检留痕等框架自动提交仍无常规推送触发面，备份单点风险窗口按天级反复出现。
  - 证据：git rev-list --count origin/main..main 实测 1；evo-1798128694 复核结论原文「#11 main 推送滞留……核查时 8 提交已被 00:10:30 的 push 顺带出清至 0」——00:10:30 即 12-25 自省提交 4ab34ace4（daily self-review: 2026-12-25）落库后的 todo 写后推送；当前唯一未推送提交 2f3c4b1e2（[fenix] knowledge: log audit 体检留痕，12-25 04:02）。
  - 调查评估：在 main 聚合提交推送面暴露，重述 2026-12-25#可改进#9（部分好转：8→1，且本窗 evo 复核实证了出清通道）。已核实事实：领先数、出清通道（todo 写后推送）、当前滞留提交逐一度核。根因同前：main 聚合提交无常规推送通道——spec 终态推送只在该 spec 终态流转时发生一次，todo 写后推送只覆盖 todo 相关提交且属偶发顺带（本窗 8 提交即被顺带带走再实证），体检留痕等框架自动提交无触发面，「滞留-顺带出清」循环稳定存在。与存量关系：推送滞留暂无 pending 承接条目（原种子 91b761057028 已随保留清理出清且未重新登记，本窗 pending 队列 21 条中无推送主题条目）；出口承接重建需重新登记后走接受闸门。结论：功能零损失、备份单点风险窗口约一天，人工一次 git push 即可出清当前存量。
  - 建议：①短期人工 git push 一次出清现存 1 提交；②重新登记「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」承接条目，随接受批次放行落常规通道。

## 2026-12-27

### 浪费
- **停滞第37窗回落至4.6分钟，自省run自身停滞未越线**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：数据摘要口径窗内仅 1 个 run 有停滞（自进化复核车道），累计 278.8 秒约 4.6 分钟纯墙钟等待，为停滞序列（…56.0→4.5→22.0→19.0→3.5→4.6）低位持平（较上窗 3.5 分钟微升 1.1 分钟）；自省 run 自身另有停滞 248.8 秒不进摘要车道归组，两车道合计约 8.8 分钟；零失败零金额损失，无 run 越单 run 300 秒累计线、零新越线告警。
  - 证据：摘要第 6 节单行 api-stall（run 级停滞聚合行）evo-1798215286 stalls=3 total=278.8s max=115.7s 与该 run 档案终态 run_metrics（run 结束时写入档案的结构化计量行）逐项吻合（latency_stall_total_seconds=278.793、latency_max=115.724、model=glm-5.3-flash）；review-2026-12-26（12-26 00:12 本地起跑的上一轮每日自省 run）档案终态行停滞 2 次合计 248.8s、单轮最长 136.6s、占其 661.0 秒墙钟的 37.6%，低于 300 秒累计线故 run_stall_budget_warning（单 run 停滞累计越线告警）台账 12 条零新增；admin-fenix-harness-1798276122（散件收编处置 run）88 轮零停滞；车道级日汇总仅 evolution 一行 278.8s 未超 30 分钟预算线。
  - 调查评估：在自进化复核与每日自省两车道零星暴露，为第 37 窗走势留痕。已核实事实：三个 run 档案终态行逐项核对吻合；越线告警台账恒 12 条与零新增互证；窗内 provider 换道零出现；全窗最长单轮 136.6 秒远低于 300 秒升级线，api_round_stall_escalated（单轮停滞超 300 秒的人工升级信号）零出现与之吻合。根因沿用多假说并存口径（网关排队/长上下文/本地网络/provider 限流，2026-11-02-evo-add-api-stall-disposition-closeout 归档留痕），本窗无新增归因证据，不预设。出口试验按 2026-11-14 修正口径（停滞合计连续回升两窗才动）：上窗 3.5 为序列最低、本窗 4.6 是回升第一窗，条件不成立。自省 run 自身越线（历窗四连例占比 49.3%→60.9%→61.1%→56.5%）本窗未复发（37.6% 低于越线），其缓解承接条目 ba8a4d007a38 仍 pending 在队，缺口本体未修仅是单窗平静。结论：低位走势留痕，零代码动作。
  - 建议：维持纯读侧不干预与「连续回升两窗」触发口径不动；下窗若再现回升即按 run_metrics 的 model 字段出停滞-模型对照报告（本窗停滞 run 均 glm-5.3-flash、字段齐备）。

### 失误
- （当日无）

### 可改进
- **幻影3条告警挂满12天，定性争议添两面新证据**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：死于 429 限流的 run 被收尾链按 result 行存在记成 success 的分类缺口（幻影成功）本窗零新例（窗内 3 个 run 全部正常终态、失败统计 0），但 3 条自省升级告警持续无人消费：两条 12-14 创建的已挂满约 12.3 天（数据摘要「已登记 12 天」两条即此），1 条 12-19 创建的挂约 7.3 天；定性争议本窗添两面互相矛盾的新证据，终裁仍悬置人工。
  - 证据：告警 b489ffb7c39a 与 816e8e8ef6e4（self_review_phantom_failure，自省分类疑幻影失败信号，2026-12-14T16:00Z 创建，分别指向 impl-add-iv-workstation-flavors-1797242412-a1 与 planner-judge-add-iv-workstation-flavors-1797243250-a1 两个 429 死亡 run）实测 handled=False；告警 485850584fff（12-19T16:01Z，指向 planner-judge-add-dashboard-shell-first-loading-1797609757-a1）同 pending；新证据一：本窗散件收编处置 run（admin-fenix-harness-1798276122）催办核查自述「两条幻影失败 escalation 经转录核实 subtype: success, is_error: True 正常收尾分叉、判定成立无实际影响」（result 行原文）；新证据二：12-25 窗 evo 复核裁定（run evo-1798042504 result 行：收尾链实为双重核验、重派 run 真实成功、核心定性被证伪）——两面矛盾并存。
  - 调查评估：在历史收尾链遗留告警面暴露，重述 2026-12-24#可改进#1、2026-12-25#可改进#4、2026-12-26#可改进#2（持续：告警龄期从 11 天到 12 天，本窗零复发属 provider 平静非防线生效）。已核实事实：三条告警台账 handled=False 与龄期逐一度核；本窗 3 个 run 终态全部正常、零 429 死亡零新例。定性争议两面并存且本窗再添一侧：admin 处置 run 经转录核实读出「判定成立、无实际影响」（即 success 与 is_error 的收尾分叉形态真实存在但零危害），与 evo 复核的「核心定性被证伪」矛盾——两个 agent 对同一档案形态读出相反结论，证据不足以裁决孰是，终裁只能人工。与存量关系：修码方向既往自进化复核已判「建议不合理」，框架车道不自动承接；core/agent_runner/runner.py 与 core/self_review.py 窗内零提交。结论：告警尾账是确定性可行动面（三条指向的 run 均零成本或产物无损、核对即可销账），分类缺口定性待人工按两面证据终裁。
  - 建议：人工按两面证据（evo-1798042504 复核裁定与 admin-fenix-harness-1798276122 催办核查）终裁定性并批量清账三条告警（比照 12-02 批量清账先例，清账注记写明裁定出处）；若认可「判定成立无实际影响」，在 run-resilience 域知识页留痕终裁依据，止住该族逐窗重述。

- **token_budget 4条空挂指向已终态spec约12天**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：token 预算三档告警（cost-observability 域入库能力，按 spec 累计 input token 触发 80%/95% 档位提醒）4 条全部 pending 空挂，指向的三个 spec 均已终态（pushed）、交付零损失——最老一条已挂约 12.1 天，narrow-review-fix-loop 两条已挂 8 天 11 小时（数据摘要超龄提醒两条即此），add-dashboard-shell-first-loading 一条约 8 天。复发敞口为每次 spec 大预算交付后档位告警都以「问题已终态、告警不灭」收尾。
  - 证据：告警 f77ce27a0d8b（12-14T14:18Z，spec add-iv-workstation-flavors 累计 81.44M/100M 预算 80% 档）、4025e2ab1835（12-18T05:01Z，spec narrow-review-fix-loop 94.13M 即 94%）与 ff23572208b8（12-18T05:10Z，同 spec 95.83M 即 96% 近满档）、7cd00c05d4f8（12-18T17:01Z，spec add-dashboard-shell-first-loading 88.09M）实测全部 handled=False；三个 spec 均为既往 pushed 件（历窗已核 STATE 终态，本窗台账零变化）；出口承接条目 60572d9d420a 与 a70fe74074b4（token_budget 出口承接）实测 status=pending 在队（12-21/12-22 登记）。
  - 调查评估：在 cost-observability 域预算告警的消费面暴露，重述 2026-12-24#可改进#3、2026-12-25#可改进#5、2026-12-26#可改进#3（持续：告警零消费、龄期累积）。已核实事实：四条告警 id/created/预算数字与龄期逐一度核，两条出口承接 pending 状态核实。根因同前三窗：token 预算档位告警按入库设计为「spec 级消耗提醒」，无「spec 终态迁移联动收口」出口——spec 已 pushed 后告警不核验关联对象终态，沿超期提醒循环空转。与存量关系：与「归档 spec 冻结告警不联动闭合」同属「告警生命周期与终态无联动」家族；出口承接不缺（两条在队），历窗「种子蒸发后无重新登记」的说法持续与台账现状矛盾（12-26 窗已更正），落地唯一卡点是接受闸门。结论：一次联动小改加人工清账即可出清。
  - 建议：在 dashboard 设置页自进化页签接受 token_budget 出口承接条目（60572d9d420a、a70fe74074b4），落地「spec 终态迁移联动收口或超期检查核验终态即静默闭合」；四条存量告警随出口落地或人工清账（清账注记指向对应 spec 已交付）。

- **告警尾账52条微降，散件收编当日闭环留1条尾账**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：告警台账（admin_alerts.json，daemon 运行期人工与自动信号的统一台账）未处理实测 52 条（上窗 56，净降 4 系 MAX_RECORDS=150 容量裁剪挤出最旧而非人工清账）；超龄升级提醒 7 条：幻影自查 2 条满 12 天、散件链 1 条约 11 天、token_budget 2 条满 8 天、另 2 条未逐条展开；窗内新建 10 条告警（stale_code 1 条加散件收编链 9 条）9 条当日闭环，唯余 1 条处置留痕 pending——同指纹同秒双条其一漏收口（家族第 4 例）。
  - 证据：python 实测 pending 52 条按 signal_type 构成：maintree_untracked_stray_first_sight（主树未跟踪散件首现 info 留痕）18、run_stall_budget_warning（单 run 停滞累计越线 warning）12、maintree_stray_wip_stale（主树 tracked 散件滞留盘点信号族）8、token_budget 4、self_review_phantom_failure 3、inconclusive_loop 2、lane_stall_daily_budget/code_review_coverage_gap/code_fix_batch_discarded/review_429_storm/maintree_untracked_stray_stale 各 1；台账总量恰 150 与 MAX_RECORDS 上限吻合（容量裁剪证据）；散件链时序：signal 告警 45744ac76a52（17:04 落账，3 文件散件滞留超宽限）→ 处置 run admin-fenix-harness-1798276122（17:08 唤起，88 轮 208.6 秒零停滞 2.10 美元）→ 17:12 直写提交 64ef74060（floorplan 架构图节点计数口径修正 3 文件）→ 同分钟 signal、处置中标记与同族 aging 派生痕迹共 8 条成批收口，唯余 559f970b4e77（disposition 处置留痕）handled=False。
  - 调查评估：在散件收编处置链收尾时暴露，重述 2026-12-24#可改进#4、2026-12-25#可改进#6、2026-12-26#可改进#4（部分好转加新事件）。已核实事实：52 条按 signal_type 逐类计数；窗内 10 条新建告警 handled 状态逐条读出（9 True 1 False）；admin run 档案终态 success 与处置叙述（choice_id=commit_stray_wip 散件收编裁决、五段模板校验通过、前置实测三件全过）逐一度核；提交 64ef74060 与 3 文件清单吻合；559f970b4e77 与 9398ba92cb6d 同秒同指纹落账（09:12:11.776/.875Z），前者未收口而后者 0.1 秒后被处置收尾联动收口。根因分层：生产面按设计工作——处置收尾 run 组联动（admin-ops 域能力）收口 7 条，同族 aging 派生痕迹随批收口（旧孤儿核查告警 9d5fc9a1d81d 落账 0.7 秒即收口即旁证）；缺口在「处置留痕类无终局出口」与「同指纹同秒双条其一漏收口」（12-01 窗双条、12-15 窗三连后的家族第 4 例，假说扫描双实例或重试落账，根因未查不预设）。与存量关系：告警出口承接条目 b6c9c39d80c9（越线随 run 归档收口、token_budget 终态联动、untracked info 终局出口三合一草稿）pending 在队；处置 run 附载 4 条催办核查已给出人工清账依据（81283395a2a5 标的物已被提交 ac0f9dcf 覆盖可安全收口、两条幻影经转录核实判定成立无实际影响、两条 info 纯留痕），清账动作仍待人工。结论：生产面当日闭环率 9/10 属正面实证，存量一次批量清账加接受批次放行出口即可出清。
  - 建议：①人工按处置 run 催办核查结论批量清账存量（81283395a2a5 注记标的物已被 ac0f9dcf 覆盖、幻影告警按核查结论销账、559f970b4e77 注记指向提交 64ef74060）；②随接受批次放行 b6c9c39d80c9 落三个出口；③下窗若再现同秒双条漏收口，核实扫描双实例与重试落账两假说。

- **接受闸门空转约22天，窗内复核9条零净产**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：自进化接受闸门（worth_spec 条目即复核判定值得立项的条目，等用户在 dashboard 设置页点同意才物化为 SPEC 的人工环节）连续约 22 天零接受（最近批次 12-05T01:44），pending 队列 20 条（上窗 21，容量清理对冲非消费）、最老 afac7c351874（跨项目条目）登记 12-19T18:35Z 约 7.2 天、decided_at 非空条目 0；本窗唯一复核 run 消费 9 条（12-26 自省产出）全部裁 worth_spec=false 零净产——六条机制承接继续滞留同一队列，五个已实证缺口的落地被同一人工卡点阻塞。
  - 证据：items.jsonl（自进化条目台账）python 实测 status=pending 恰 20 条、drafts 目录 20 个、decided_at 非空 0 条；窗内复核 run evo-1798215286（12-26 00:14-00:32 本地，295 轮 1064 秒 12.66 美元 glm-5.3-flash）result 自述「9 条条目全部判定完毕，worth_spec 均为 false（无 SPEC 草稿，自检 SPEC_OK）」；机制承接六条实测 pending：ba8a4d007a38（自省越线缓解）、3c1d09e7d1f5（复核删除拦截告知）、13671e92aead（纯文本收敛试验）、60572d9d420a 与 a70fe74074b4（token_budget 出口）、b6c9c39d80c9（告警尾账三出口）；窗内另登记 1 条跨项目 pending 47fcb6a6eddf（fenix-desktop 的 code-review 离群初筛阈值过敏条目，12-26 02:21 本地）。
  - 调查评估：在自进化条目接受闸门暴露，重述 2026-12-24#可改进#5、2026-12-25#可改进#7、2026-12-26#可改进#5（持续：空转约 21 天到约 22 天，队列 21→20 系保留清理对冲非消费）。已核实事实：台账状态分布、decided_at 精确口径、六条承接与一条跨项目新登记逐一度核；复核 run 终态与裁决自述逐字核实。根因同前：接受是设计内人工闸门（self-evolution 域能力页明文 auto_accept 缺省假时保持 pending 等用户决定），非调度故障；复核管线本窗工作正常且质量良好（295 轮深度复核、全部不立项的保守裁决），仅人工出口停摆。与存量关系：pending 有界配额保护规则（evo-evolution-item-retention-pending-quota）已入真相源与代码生效链（12-26 窗核实更正），六条机制承接分别对应幻影告警出口、token_budget 出口、自省越线缓解、删除拦截告知、纯文本收敛试验等已实证缺口的唯一落地路径，一次批量裁决可同时解锁。结论：持续空转纯因人工面未动作，一次批量裁决即大头出清。
  - 建议：在 dashboard 设置页自进化页签对 20 条 pending 批量裁决（优先放行 ba8a4d007a38、3c1d09e7d1f5、13671e92aead、60572d9d420a、a70fe74074b4、b6c9c39d80c9 六条机制承接；已被后续工作兑现或证伪的条目直接拒绝以免空转立项），或打开 self_evolution.auto_accept 根除排队。

- **audit仲裁29条零消费约88天，体检两轮零变化**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：知识体检（knowledge audit，对 spec/knowledge 规则冲突与过期项的周期巡检）的 29 条待人工仲裁疑点（escalated 级）零消费持续，最老 first_seen 2026-09-30 约 88 天（todo 聚合口径 84 天为 12-23 拍数字），仲裁登记文件仍不存在；12-25 与 12-26 两轮体检结果逐字一致「修 0 / 转写 0 / 待人工 65 / 过 8」，知识矛盾悬置欠账本体不动。
  - 证据：findings 台账 .fenix/knowledge_audit_findings.json python 实测 escalated 29/exempt 20/suspected 5（共 54 条，键为指纹），escalated 最老 first_seen=2026-09-30；仲裁文件 .fenix/knowledge_audit_arbitration.json（人工按 fingerprint/decision/decided_at/note 逐条登记、框架检查点自动消费的文件）ls 实测不存在；spec/knowledge/log.md 尾两行体检记录逐字一致（12-25 04:02 与 12-26 04:00 均为「修 0 / 转写 0 / 待人工 65 / 过 8」，12-26 一拍为窗内提交 1e9ff9576）；todo.md 头部聚合提醒仍为「29 条待人工仲裁（最长龄期 84 天）……已降频为每周一拍、欠账仍在」。
  - 调查评估：在知识体检的人工消费面暴露，重述 2026-12-24#可改进#6、2026-12-25#可改进#8、2026-12-26#可改进#6（持续：escalated 29 条持平，实际最老龄期约 87 天到约 88 天）。已核实事实：findings 状态分布与最老龄期、仲裁文件缺位、体检日志序列、todo 聚合行在档逐一度核；12-26 04:00 体检零修复零转写。根因同前：仲裁只能由人工按指纹登记（框架仅负责聚合提醒、龄期计数与 disputed 页注记），用户侧长期未执行，属人工闭环缺失非框架缺陷；降频提醒（每周一拍，下一拍约 12-30）已使提交噪音止住，欠账本体不因降频消解。与存量关系：体检与提醒机制按设计工作。结论：人工一次按指纹登记即可大头出清。
  - 建议：人工一次性按 findings 台账 29 条 escalated 指纹在 .fenix/knowledge_audit_arbitration.json 登记仲裁决定（fingerprint/decision/decided_at/note），框架检查点自动消费后提醒即停。

- **复核run删除拦截第4窗，本窗唯一复核run命中**
  - 自进化：问题成立 / 建议合理 / — 不需要
  - 影响：自进化复核 run 收尾清理分片目录被删除禁令防线（主树 run 删除禁令机械防线，PreToolUse hook）拦截的形态连续第四窗出现：本窗唯一复核 run 收尾删除被拦截后按既有口径放弃留痕，空耗数轮尝试；本 run 的 .parts 分片残留已被框架收尾兜底清理（maintenance_runs.py 的 _delete_evolution_parts_dir）出清，主产物完整无损失，纯空耗轮次代价。
  - 证据：evo-1798215286 result 行原文「分片目录 out-evo-1798215286.json.parts/ 的删除被主树删除禁令防线（PreToolUse hook）拦截，按既有口径保留由框架收尾兜底清理（maintenance_runs.py 的 _delete_evolution_parts_dir），主产物已完整落盘并通过 json.tool 校验」；ls .fenix/evolution/ 实测无 out-evo-1798215286 相关残留（本 run 的 .parts 已被兜底清理出清），存量仅余 4 个旧 .parts 目录加 tmp 一件；承接条目 3c1d09e7d1f5（复核 run 提示词补产物区删除禁令声明）实测 pending。
  - 调查评估：在自进化复核车道收尾段暴露，重述 2026-12-24#可改进#7、2026-12-25#可改进#2、2026-12-26#可改进#7（持续：第四窗，命中面 3/3→3/3→2/3→1/1）。已核实事实：run result 原文逐字核实；残留目录清单实测，本 run 残留已被框架兜底清理出清（12-26 窗核实的兜底清理面本窗实测生效），历窗「残留无限累积」的担忧收敛为「每 run 空耗数轮提示词试错」。根因同前三窗：删除禁令防线与复核 run 收尾习惯冲突，提示词未声明「.fenix 产物区删除被防线禁止、分片目录保留由框架管理」，逐 run 现场试错；防线本身按设计工作（拦住即止、主产物完整且校验通过）。与存量关系：承接已入队（3c1d09e7d1f5，12-24 窗登记），卡点在接受闸门。结论：提示词告知缺口确定性可修，承接在途。
  - 建议：在 dashboard 设置页自进化页签接受 3c1d09e7d1f5，落地「复核 run 提示词补产物区删除禁令声明」，消除逐 run 现场试错。

- **main推送缺位第9窗，2提交滞留最长约20小时**
  - 自进化：问题成立 / 建议部分合理 / — 不需要
  - 影响：本地 main 领先远端 origin/main 2 个提交（12-26 04:00 体检留痕与 17:12 散件收编），滞留分别约 20.1 小时与 6.8 小时未上 GitHub——上窗点名的 1 提交已被 12-26 00:12 自省提交的 todo 写后推送顺带出清后新批再滞留，通道缺位本体第 9 窗持续，这批交付为单机孤本，备份单点风险窗口按天级反复出现。
  - 证据：git rev-list --count origin/main..main 实测 2：1e9ff9576（12-26 04:00 [fenix] knowledge: log audit 体检留痕）与 64ef74060（12-26 17:12 [fenix] admin: 提交主树散件 WIP）；12-26 00:12 的 4fdaa378d（daily self-review）与 00:32 的 d0ecf80d4（evolution 标记回写）不在滞留列表（已被 todo 写后推送顺带带走）；窗内 daemon 日志零本仓推送失败记录。
  - 调查评估：在 main 聚合提交推送面暴露，重述 2026-12-25#可改进#9、2026-12-26#可改进#8（持续：第 9 窗，「滞留-顺带出清」循环再转一轮）。已核实事实：领先数、两提交时刻与内容、出清通道（todo 写后推送）逐一度核。根因同前八窗：main 聚合提交无常规推送通道——spec 终态推送只在该 spec 终态流转时发生一次，todo 写后推送只覆盖 todo 相关提交且属偶发顺带，体检留痕与 admin 散件收编等框架自动提交无触发面。与存量关系：推送滞留暂无 pending 承接条目（原种子 91b761057028 已随保留清理出清且未重新登记，本窗 pending 队列 20 条中无推送主题条目）；出口承接重建需重新登记后走接受闸门。结论：功能零损失、备份单点风险窗口约一天，人工一次 git push 即可出清当前存量。
  - 建议：①短期人工 git push 一次出清现存 2 提交；②重新登记「main 聚合提交滞留超阈值（如 1 小时）自动续推或落 admin 信号」承接条目，随接受批次放行落常规通道。

- **纯文本轮第9窗零命中，admin处置run边缘样本50%**
  - 自进化：问题部分成立 / 建议合理 / — 不需要
  - 影响：纯文本轮离群维（无工具调用的模型回复轮，轮数>100 且占比>50%）本窗零命中：窗内 3 个 run 占比 46.4%（自省 run，轮数 28 不过线）、8.8%（自进化复核）、50.0%（admin 处置 run，轮数 88 不过线的边缘样本）——admin 车道连续第二窗出现贴 50% 线的边缘样本（12-16 窗 58% 恰 100 轮先例后第二例），初筛双条件线无一 run 通过；每窗千轮级无工具调用轮的 token 空耗敞口暂歇。
  - 证据：三个 run 档案终态 run_metrics 逐一度核：review-2026-12-26 turns=28/text_turns=13（46.4%）、evo-1798215286 turns=295/text_turns=26（8.8%）、admin-fenix-harness-1798276122 turns=88/text_turns=44（50.0%），model 均 glm-5.3-flash；窗内 code-review 与 code-fix 车道零 run，摘要初筛离群零行与档案复核一致；agents/ 模板实测 administrator.md 无输出纪律节（历窗 12-13 窗结论，本窗未见反证）。
  - 调查评估：输出纪律观察线（2026-11-27 观察窗起）第 9 窗回访，重述 2026-12-24#可改进#8、2026-12-25#可改进#3、2026-12-26#可改进#1 的观察面（零命中，连窗计数归零）。已核实事实：三 run 占比与 model 字段按档案终态行核对一致。止损判据（planner-plan-output-discipline 能力页：连续 3 轮观察窗占比无压降才转模型版本对照）计数归零；admin 车道边缘样本按现行规则（同车道连续两窗命中才做收敛试验）两窗均未过双条件线（轮数<100），属贴线形态留痕——若下窗 admin run 轮数破百且占比仍 ≥50% 即构成该车道首窗命中。根因不预设（模型输出行为波动与处置叙述密集形态两假说并存）。与存量关系：输出纪律节覆盖 planner-plan/code-review/code-fix 三模板，administrator 模板无该节；收敛试验承接条目 13671e92aead pending 在队（历窗「种子蒸发」的说法已更正为在队）。结论：观察留痕，零代码动作。
  - 建议：按止损判据继续观察；admin 车道若下窗再现 ≥50% 且轮数破百构成首窗命中，比照三模板既有做法评估补输出纪律节或按 model 字段做模型对照；承接落地路径为接受闸门放行 13671e92aead。
