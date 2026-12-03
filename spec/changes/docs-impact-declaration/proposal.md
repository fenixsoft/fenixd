# docs-impact-declaration

## Why

文档同步治理的五层机制（docs/plans/2026-12-02-help-docs-improvement-benchmark.md §5 落地节奏）中，检出层（docs_lint）与漂移检测层（docs-claims）分别解决「改坏了被拦」与「事后抓漂移」，但都拦不住最根源的漏损形态：**该改没改**——SPEC 改动了某能力面，但「想起要同步帮助文档」是记忆性义务，记忆性义务必然漂移。

本项目已有同族先例证明义务显式化+机械核的可行性：配置类需求强制同步设置界面（spec-authoring-conventions）、平台移植类 SPEC 强制观测交付项（platform-port-observability-checklist，起草检查单+评审维度双生效点）。本 SPEC 为「人类文档影响面」建立同级别的机械机制：立项时声明、晋升时机械校验，把「文档要不要跟着改」从人的记忆题变成状态机的必经节点。

## What Changes

- proposal 模板（`schemas/spec-driven/templates/proposal.md`）新增 `## Docs Impact` 段与 fenced yaml 声明块骨架：`impacted_docs`（受影响 docs/help 篇目路径）、`knowledge_pages`（受影响知识页路径）、`no_impact`（显式无影响理由），三者语义为「必须声明，包括声明无影响」。
- 两条程序化 proposal 生成通道（`core/code_review.py` `_proposal_md` 的 `fix-cr-*`、`core/pm_engine/family.py` `_do_legacy_fix_spec_bug_found` 的 `fix-{parent}`，硬编码模板不经 schemas/ 模板文件）各内置静态 `no_impact` 声明块——机械生成 SPEC 同样落字满足「不允许缺块」，不做名称前缀豁免（design D8）。
- `core/deliverables.py` 新增纯函数 `extract_docs_impact` / `lint_docs_impact`：从 proposal.md 提取声明块，校验结构合法性与声明路径在主树存在性；内置注册日期截止常量，截止前注册的存量 SPEC 一律豁免（零豁免棘轮，自到期无持久豁免清单）。
- `core/pm_engine/promotion.py` 晋升链挂第四项 lint（`_lint_docs_impact`，复用 `_lint` fail-open 执行器），缺块/结构非法/路径不存在拦截 drafted→ready 晋升。
- 知识域 docs-help 新增 `docs-map.md` 能力面→帮助文档映射表（起草时的查表依据，纯参考，lint 不消费）。
- `tests/test_docs_impact.py` 覆盖提取正反例、路径存在性、截止豁免、晋升集成，以及「声明块不泄漏进 Deliverables 硬组」守卫。

## Capabilities

### New Capabilities
- `docs-impact-declaration`: proposal 文档影响声明块的格式契约、机械校验（晋升 lint 门）与模板骨架供给。

### Modified Capabilities
<!-- 无 spec 级行为变更的既有能力 -->

## Impact

- 代码：`core/deliverables.py`（新增提取与 lint 纯函数）、`core/pm_engine/promotion.py`（晋升 lint 链第四项）、`core/code_review.py` 与 `core/pm_engine/family.py`（程序化生成模板补静态声明块，design D8）、`schemas/spec-driven/templates/proposal.md`（模板骨架）。
- 知识：`spec/knowledge/domains/docs-help/docs-map.md`（新建映射表）、`spec/knowledge/domains/docs-help/_domain.md`（索引行）。
- 测试：`tests/test_docs_impact.py`（新建）。
- 行为影响面：截止日常量设定后，所有新注册 SPEC 的 drafted→ready 晋升需通过声明校验；存量在飞 SPEC（含 fix-help-center-delivery / restructure-help-docs-ia / expand-help-docs-coverage-ux）经截止豁免不受影响。
- 后续依赖：评审门与收尾自检（docs-sync-gates，另立 SPEC）消费本机制产出的声明块。
