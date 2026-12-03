# 帮助文档改进基线

<!-- knowledge: capability=help-docs-improvement-baseline rev=1
     sources=spec/knowledge/_inbox/done/ai-native-sdlc-benchmark-2026-12.md -->

`docs/help/` 文档体系相对一线平台文档体系的缺口基线与改进主线定调：登记当前仍然成立的缺口与推进方向，缺口修复落地后由后续折叠更新本页。

## 规则

- 维护机械化缺位：帮助文档的全部纪律（覆盖面、链接有效性、反偏差）当前为纯人工维护，仓库 `.github/workflows/` 无任何 docs lint 类机器守卫；改进方向为断链与纪律检查进 CI。
- 目录 IA 三套排序并存：同一文档集有三套排序口径——文件名两位编号序、README 目录序、帮助中心阅读动线序（HELP_DOC_ORDER，刻意与编号序解耦）——互不一致且目录无主题分组（编号即目录）；改进方向为 IA 重组、按主题分组。
- runbook 混编：运维 runbook（`13-self-update.md` 自动更新排障、`15-dsh-harness-runbook.md` dsh 通道运行手册）与教学型使用文档混编在同一编号序列；改进方向为分类归置。
- 越界引用残留：`13-self-update.md` 首尾两处引导读者前往仓库 `docs/install.md`，该目标在帮助中心内不可达（越出 `docs/help/` 文档集边界）；越界指引属交付破损类缺陷的残留形态。
- LLM 直读通道缺位：文档体系当前无 `llms.txt` 等 LLM 直读通道；该通道对本框架有双重意义——框架的用户本身即 agent；改进方向为建设 llms.txt 通道。
- 改进主线三段待推进：IA 重组 → 维护机械化 → LLM 通道；改进方案全文（含 P0 止损 / P1 结构重组 / P2 覆盖补全路线与「明确不建议做」清单）见仓库 `docs/plans/2026-12-02-help-docs-improvement-benchmark.md`。

## 代码锚点

- 阅读动线与伺服白名单单源：`core/dashboard/server.py`（HELP_DOC_ORDER 顺序表与文档/图片伺服白名单）
- docs lint 缺位判据：`.github/workflows/`（无文档检查流水线）
- 越界引用实例：`docs/help/13-self-update.md`

## 溯源

- 2026-12-03 ai-native-sdlc-benchmark-2026-12（spec/knowledge/_inbox/done/ai-native-sdlc-benchmark-2026-12.md） — 建页：登记仍成立的缺口基线（无 docs lint 守卫、三套排序漂移、runbook 混编、越界引用、llms.txt 缺位）与改进主线方向；审计时点的交付破损结论（帮助中心 6 图死链、HELP_DOC_ORDER 漏登 16 号）已由 fix-help-center-delivery 修复落地，不作为缺口登记
