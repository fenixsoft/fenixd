# 帮助文档改进基线

<!-- knowledge: capability=help-docs-improvement-baseline rev=3
     sources=spec/knowledge/_inbox/done/ai-native-sdlc-benchmark-2026-12.md,spec/changes/rewrite-help-docs-for-users -->

`docs/help/` 文档体系相对一线平台文档体系的缺口基线与改进主线定调：登记当前仍然成立的缺口与推进方向，缺口修复落地后由后续折叠更新本页。

## 规则

- 维护机械化缺位：帮助文档的全部纪律（覆盖面、链接有效性、反偏差）当前为纯人工维护，仓库 `.github/workflows/` 无任何 docs lint 类机器守卫；改进方向为断链与纪律检查进 CI。
- 目录 IA 曾三套排序并存且无主题分组（编号即目录）：已由 restructure-help-docs-ia 落地 IA 重组（四组主题分组 + 根级 README/install）；README 目录序与帮助中心阅读动线序（HELP_DOC_ORDER）仍刻意与组内编号序解耦，属设计内取舍非缺口。
- runbook 混编（已由 restructure-help-docs-ia 分类归置落地）：运维 runbook（13 自动更新排障、15 dsh 通道运行手册）曾与教学型使用文档混编同一编号序列；现已归入 runbooks/ 运维手册组。
- 越界引用残留（已由 restructure-help-docs-ia 收编落地）：13 号曾首尾两处引导读者前往仓库根部署手册，该目标曾越出 `docs/help/` 文档集边界；部署手册已收编为根级附录 `docs/help/install.md`，越界指引消除。
- LLM 直读通道缺位：文档体系当前无 `llms.txt` 等 LLM 直读通道；该通道对本框架有双重意义——框架的用户本身即 agent；改进方向为建设 llms.txt 通道。
- 语言表达缺口（已由 rewrite-help-docs-for-users 落地折叠）：读者身份漂移（help 名义面向用户、实际写给维护者 / agent：内部标识符密度高、RFC-2119 规范语言 11 处、内部 SPEC slug 53 处、源码行号与日志原文入文、install.md 自认面向部署 agent）——现以「读者分层 + 写作契约」落知识页，并由 docs_lint 第⑥项（R1–R5）机械守卫；机制覆盖面契约「每处附 file:line」由用户视角两段式取代，源码锚点归业务域能力页、help 链接指向。
- 图表缺口（已由 rewrite-help-docs-for-users 落地折叠）：门面图全用 Mermaid 自动布局（无排版层级、CJK 裁切）——现五类门面图（闭环四步 / 状态机 / Agent 拓扑 / full vs fast-track / 验证三步）改为 `docs/help/diagrams/` 手写语义 SVG（零颜色字面量、类名词表、散文 alt ≥ 40 字），帮助页 `img` 组件运行时内联净化渲染 + `.fenix-diagram` 词表随主题切换；时序图保留 Mermaid。
- 页型缺口（已由 rewrite-help-docs-for-users 落地折叠）：缺选路线入口 / 第一个真实 SPEC 教程 / 场景页 / 为什么页 / Agent 深度页 / 推送之后 / 成本预算 / 获取帮助——现 README 重写为「你手上有 → 走哪条路」路由表，新增 12 篇（22–27、30–35）与贯穿示例项目「团队书签墙」，02-concepts 重写为枢纽页、03/07/install 用户视角重写。
- 仍待立项的后续方向：团队采用指南、多人协作场景页（本次非目标，待用户立项）；`docs/help/diagrams/` 的 SVG「零颜色字面量」是否进 docs_lint 第⑦项亦待后续评估（当前由 SPEC 场景 + 评审核对）。
- 改进主线三段待推进：IA 重组 → 维护机械化 → LLM 通道；改进方案全文（含 P0 止损 / P1 结构重组 / P2 覆盖补全路线与「明确不建议做」清单）见仓库 `docs/plans/2026-12-02-help-docs-improvement-benchmark.md`。

## 代码锚点

- 阅读动线与伺服白名单单源：`core/dashboard/server.py`（HELP_DOC_ORDER 顺序表与文档/图片伺服白名单）
- docs lint 缺位判据：`.github/workflows/`（无文档检查流水线）
- 越界引用实例（收编前旧径）：`docs/help/runbooks/13-self-update.md`

## 溯源

- 2026-12-03 restructure-help-docs-ia（spec/changes/restructure-help-docs-ia/） — 折叠更新：IA 重组、runbook 归置、部署手册收编三项缺口落地；旧路径引用改指分组新径
- 2026-12-03 ai-native-sdlc-benchmark-2026-12（spec/knowledge/_inbox/done/ai-native-sdlc-benchmark-2026-12.md） — 建页：登记仍成立的缺口基线（无 docs lint 守卫、三套排序漂移、runbook 混编、越界引用、llms.txt 缺位）与改进主线方向；审计时点的交付破损结论（帮助中心 6 图死链、HELP_DOC_ORDER 漏登 16 号）已由 fix-help-center-delivery 修复落地，不作为缺口登记
- 2026-12-16 rewrite-help-docs-for-users（spec/changes/rewrite-help-docs-for-users/） — 折叠语言表达 / 图表 / 页型三类缺口落地记录；保留团队采用指南、多人协作场景页作为后续方向
