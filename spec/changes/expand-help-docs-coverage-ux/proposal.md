# Proposal: expand-help-docs-coverage-ux

## Why

报告一（docs/plans/2026-12-02-help-docs-improvement-benchmark.md）P2 层改进：九家一流 AI-Native SDLC 平台文档体系普遍具备的四样东西，fenix 当前缺失——

1. **覆盖缺口**：安全与隐私、API 参考、升级与迁移、最佳实践四类内容没有任何成篇文档（散落在 install.md §12、12-faq 与 13-self-update、02-concepts 等处），而这是对标平台标配章节。
2. **体验缺口**：帮助中心只有全文渲染——无小节目录（长文导航靠滚动）、无搜索（找内容靠通读）、无上下篇（读完一篇即断头）、无反馈通道（读者卡住无处可说）；对标平台全部具备小节 TOC + 站内搜索 + 阅读动线 + 反馈。
3. **防劣化缺口**：P0 修掉的裂图断链、P1 收敛的双写漂移，如果没有机械检查器，开发过程中还会再犯。九家平台全部在 CI 里跑文档 lint（断链/锚点/图片检查）。fenix 需要一个 `scripts/docs_lint.py` 把这些检查固化进 pytest full-suite。
4. **LLM 通道缺口**：Anthropic/Claude Code/Fastly 等均提供 llms.txt 作为 agent 可读文档索引；fenix 的文档对 agent 消费无此通道。需要静态 `docs/help/llms.txt`（目录 + 每篇路径 + 一句话简介）与 100% 覆盖断言。

本 SPEC 是帮助文档治理三步走（P0 止损 → P1 结构 → P2 覆盖与防劣化）的最后一步，depends_on restructure-help-docs-ia（新章落位依赖 P1 的分组结构）。

## What Changes

- **New capability `help-docs-lint`**：`scripts/docs_lint.py` 文档机械检查器——相对链接与 #锚点解析、图片引用文件在场、哨兵值双写检测（同口径数值全目录 grep 命中 >1 处告警）、知识页↔代码符号一致性（知识页引用的 file: 符号在代码中存在）；`tests/test_docs_lint.py` 包装进 pytest full-suite。
- **New capability `help-llms-txt`**：`scripts/gen_llms_txt.py`（生成 + `--check` 双模式）产出 `docs/help/llms.txt` 并入库；断言 llms.txt 覆盖 = 帮助文档全集 100%。
- **Modified help-docs**：新增四章节——`guides/17-safety-privacy.md`（安全与隐私）、`reference/18-api-reference.md`（API 参考）、`runbooks/19-upgrade-migration.md`（升级与迁移，吸收 install.md §12 与 13/FAQ 散点）、`guides/20-best-practices.md`（最佳实践）；新增 `docs/help/CHANGELOG.md` 重大变更记录契约；四新章 + CHANGELOG 登记 HELP_DOC_ORDER。
- **Modified help-center**：五项体验升级——小节 TOC（markdown 标题提取 + 滚动联动）、站内搜索（前端内存倒排索引，中文 bigram + 英文词）、上下篇导航（按 HELP_DOC_ORDER 动线）、文档反馈（POST /api/help/feedback 追加写 .fenix/help_feedback.jsonl）、导航双语最小集（组标题与关键操作词进 fenix.locale 词条，未覆盖回退中文）。

## Impact

- Specs：help-docs-lint（New）、help-llms-txt（New）、help-docs（Modified）、help-center（Modified）
- Code：core/dashboard/routes/help_routes.py（反馈端点）、core/dashboard/static/src/pages/help/index.tsx（TOC/搜索/上下篇/反馈/双语）
- Docs：docs/help/ 新增 5 文件（四章 + CHANGELOG）+ llms.txt + README 目录更新
- Scripts/Tests：scripts/docs_lint.py、scripts/gen_llms_txt.py、tests/test_docs_lint.py（均新建）
- Knowledge：docs-help 域知识页同步（help-center.md、help-docs.md、新建 docs-lint.md + _domain.md 索引）
