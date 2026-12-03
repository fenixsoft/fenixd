# AI-Native SDLC 对标基线

<!-- knowledge: capability=benchmark-baseline rev=1
     sources=spec/knowledge/_inbox/done/ai-native-sdlc-benchmark-2026-12.md -->

本页登记框架相对一线 AI-Native SDLC 平台的对标结论基线：对外定位口径、系统性差距边与优先级需求清单的裁决，供立项排期与对外宣传检索。

## 规则

- 独有领先支柱（对外定位口径，保持并对外宣传）：确定性验证闭环（冻结场景 + 零 LLM 验证引擎 + 证据裁决）、治理自愈双车道、本地成本计价、知识真相源、harness 中立。对标核查结论：一线平台无一具备等价的验证链。
- 系统性差距集中在四条边：① 触发与集成面——一线平台全部原生活在 GitHub/Slack/工单等外部入口，本框架仅活在会话内；② 执行安全面——一线平台均有声明式沙箱/权限策略；③ 扩展生态面——MCP server、公开 API、插件机制是行业标配；④ 代码库理解面——一线平台自动生成架构级理解，本框架依赖人工投喂知识。
- 优先级判据：P0 = 补上后核心循环的「入口与安全」即告完整（不做则只能活在会话里）；P1 = 运营成熟度；P2 = 生态与远期形态。
- P0 五件套（第一批立项建议，五个独立 SPEC）：agent 权限策略（声明式 allow/deny/ask：网络开关、命令白名单、文件路径边界，按车道/SPEC 级配置）、推送防自批硬规则（approve 记录必须来自人工通道身份，PR reviewer 黑名单含框架自身身份）、Git 平台原生触发（issue 指派/标签立项、PR 评论命令触发修复或审查车道）、MCP server 面（立项/查 SPEC/查告警/触发审批/读裁决工具化）、公开 API 契约（`/api/*` 升格为版本化公开契约 + OpenAPI 文档 + webhook 出站）。防自批为独立小 SPEC、立即可做；第六条 P0 为 PR 输出通道（SPEC 完成后自动开 draft PR），依赖第一批。
- 需求清单载体：完整 24 条需求（P0×6 / P1×9 / P2×9）、依赖图与建议立项顺序登记于仓库 `docs/plans/2026-12-02-ai-native-sdlc-gap-requirements.md`；docs/help 改进方案全文登记于 `docs/plans/2026-12-02-help-docs-improvement-benchmark.md`。对标覆盖 17 家平台全景核实与一线平台深读（Factory、Port、Devin、Codex、Copilot、Cursor、Amp、Kiro、OpenHands、SpecKit、Backstage、Cortex、OpsLevel），外部来源 URL 全表见报告二附录。

## 代码锚点

无独立实现载体

## 溯源

- 2026-12-03 ai-native-sdlc-benchmark-2026-12（spec/knowledge/_inbox/done/ai-native-sdlc-benchmark-2026-12.md） — 建页：登记独有领先五支柱对外定位口径、四条系统性差距边、P0 五件套（第一批立项建议）与 24 条需求清单载体
