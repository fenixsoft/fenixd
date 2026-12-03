# AI-Native SDLC 对标结论（2026-12-02）

## 背景

用户要求调研当前 AI-Native SDLC 工具平台（指定 Factory、Port 两家并要求扩充），阅读其文档体系，产出两份分析：fenix docs/help 改进方案、fenixd 能力补全需求清单。调研由 10 条并行线完成：17 家平台全景核实 + 9 家深读（Factory/Port/Devin/Codex/Kiro/Cursor/Amp/OpenHands+SpecKit/Copilot/Backstage/Cortex/OpsLevel）+ fenix docs/help 全量审计。

## 结论

- **fenixd 独有领先**（保持并对外宣传）：确定性验证闭环（冻结场景+零 LLM 引擎+证据裁决）、治理自愈双车道、本地成本计价、知识真相源、harness 中立。对标 9 家无一有等价验证链。
- **系统性差距集中在四条边**：触发与集成面（对手全在 GitHub/Slack/工单里，fenixd 只在会话里）、执行安全面（对手均有声明式沙箱/权限策略）、扩展生态面（MCP/公开 API/插件是行业标配）、代码库理解面（对手自动生成架构 wiki）。
- **P0 需求五件套**：agent 权限策略（allow/deny/ask 声明式）、推送防自批硬规则、Git 平台原生触发（issue 指派/PR 评论）、MCP server 面、公开 API 契约+webhook。
- **回避**：Google Jules 已发布 Turndown（2026-10-29）进入关停程序。
- **docs/help 改进主线**：交付破损（帮助中心 6 图全裂、越界断链）→ IA 重组（编号即目录无分组、三套排序漂移、runbook 混编）→ 维护机械化（全部文档纪律纯人工且已被违规证伪，无断链/lint CI）→ LLM 通道（llms.txt 对 fenix 有双重意义：用户即 agent）。

## 证据

- 报告全文：`docs/plans/2026-12-02-help-docs-improvement-benchmark.md`（报告一）、`docs/plans/2026-12-02-ai-native-sdlc-gap-requirements.md`（报告二，含 24 条需求清单 P0×6/P1×9/P2×9 与依赖图）。
- 本地审计证据：`core/dashboard/server.py:83-100`（HELP_DOC_ORDER 漏登 16 号）、`core/dashboard/routes/help_routes.py:105-106`（字典序兜底）、`docs/help/runbooks/13-self-update.md:5,220`（越界断链，审计时点旧径）、`docs/help/guides/16-prototype-annotation.md`（6 图死链，server.py:80 白名单仅 .md）、`.github/workflows/` 无 docs lint。
- 外部来源：URL 全表见报告二附录（docs.factory.com、docs.port.io、docs.devin.ai、learn.chatgpt.com、kiro.dev、docs.x.ai、github.github.io/spec-kit、docs.openhands.dev、ampcode.com/docs 等，均为 2026-12-02 实抓）。
