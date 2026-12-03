# 验证报告：docs-impact-declaration

> ⚠️ 本报告由框架于 2026-12-03T15:57:48Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-03T15:57:41.272431+00:00+run-result@mtime1796313465998316003

## 结论：✅ 通过（verified）

**状态：verified — 13/13 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 13/13 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 13 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 2.61M |
| 本链增量 Token（输出） | 0.05M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| extract-docs-impact-valid-forms | extract_docs_impact 提取三合法形态：清单型（impacted_docs+knowledge_pages 路径数组原样保留）、无影响型（no_impact 非空、数组空）、混合型；且同文档前部存在其他 fenced 代码块时 Docs Impact 段内 yaml 定位正确（多 fenced 块共存）。被测入口 core/deliverables.py（tasks 1.1，proposal 提取契约见 core/deliverables.py:408 extract_paths_typed 同族 fence-first 口径） | pass | 0/4 | - |
| extract-docs-impact-invalid-forms | extract_docs_impact 反例：普通四段 proposal（缺段）→ None；含 ## Docs Impact 段但无 fenced yaml 块 → None；段内 yaml 语法损坏 → None。被测入口 core/deliverables.py extract_docs_impact（tasks 1.1） | pass | 0/4 | - |
| lint-docs-impact-path-validation | lint_docs_impact 路径与形态校验：tmp 项目根夹具下，合法清单（docs/help/ 与 spec/knowledge/ 下真实存在路径）零违规；越界路径（docs/help/ 与 spec/knowledge/ 之外）与不存在路径逐条违规并列出路径；三字段全空违规；no_impact 非空合规（design D7 越界判违规）。被测入口 core/deliverables.py lint_docs_impact（tasks 1.3，签名 (spec_dir, project_root) 对齐 promotion.py:394 执行器调用形态） | pass | 0/6 | - |
| lint-docs-impact-cutoff-exemption | 截止豁免与 fail-closed：.spec.yaml created 早于 DOCS_IMPACT_CUTOFF 的 SPEC 无声明块也零违规（零豁免棘轮，design D3）；created 缺失按未豁免处理（缺块判违规）；created 不可解析同判违规；无 proposal.md 放行（尚未起草非本门职责）。夹具 created 用 yaml date-only 形态（实锚 spec/changes/docs-impact-declaration/.spec.yaml:2）。被测入口 core/deliverables.py lint_docs_impact + DOCS_IMPACT_CUTOFF 常量（tasks 1.2/1.3） | pass | 0/5 | - |
| promotion-lint-executor-wiring | 晋升 lint 执行器接线：经 core/pm_engine/promotion.py:381 _lint 执行器形态调用（fn 名 lint_docs_impact 经 getattr(deliverables, fn_name)(spec_dir, project_root) 解析，promotion.py:394）返回与直接调用 lint_docs_impact 一致（缺块超截止 SPEC 违规非空、合规 SPEC 零违规）；lint 函数自身抛异常时按 fail-open 语义 WARNING 留痕放行（返回空违规）。被测入口 core/pm_engine/promotion.py _lint/_lint_docs_impact（tasks 2.1，spec 5.3） | pass | 0/4 | - |
| promotion-docs-impact-prefix-single-source | 违规消息前缀治理：前缀「docs-impact 声明 lint 未通过：」在全库 core/ 内仅 promotion.py 一个生成点（不与 TASKS_LINT_MSG_PREFIX 共用拼接，EventBus 唤醒匹配字面量敏感面，tasks 2.2）；promotion.py 含 _lint_docs_impact 定义且 promote_drafted 体内调用该函数（第四项 lint 挂链源码锚点）；前缀旁有唯一生成点注释登记。被测入口 core/pm_engine/promotion.py:17 TASKS_LINT_MSG_PREFIX 同族注释纪律（:10-17） | pass | 0/5 | - |
| deliverables-proposal-fence-isolation | D5 隔离守卫：含 Docs Impact 声明块的 proposal.md 过 Deliverables 提取器 extract_paths_typed，硬组 deliverables（new/modify/delete 存在性硬校验桶）不含块内路径（references 软组允许）；同 spec 目录 tasks.md 的 ## Deliverables 声明段经 extract_declared 解析行为不受 proposal 声明块影响（既有解析回归）。被测入口 core/deliverables.py:408 extract_paths_typed（proposal doc_kind 判定 :441）与 extract_declared:567（design D5，tasks 1.4/spec 5.4） | pass | 0/3 | - |
| template-skeleton-present | 模板骨架落位与既有结构回归：schemas/spec-driven/templates/proposal.md 在既有四段（Why/What Changes/Capabilities/Impact）之后追加 ## Docs Impact 段与 fenced yaml 三字段骨架（impacted_docs/knowledge_pages 空数组注释 + no_impact），骨架形态与 design D1 一致；既有四段标题不丢失。被测入口 schemas/spec-driven/templates/proposal.md（tasks 3.1，现状四段实测无 Docs Impact 块） | pass | 0/7 | - |
| spec-gen-instructions-delivers-skeleton | 下发链路零改动验证：python3 bin/fenix_spec.py instructions proposal --change docs-impact-declaration（tracked 路径；tasks 3.2 字面 .fenix/bin/ 为未跟踪软链布局、worktree 验证树不可达，bin/ 真身 core/spec_gen.py:461 instructions 同一下发体）返回 JSON 的 template 字段含 ## Docs Impact 段与 impacted_docs/knowledge_pages/no_impact 三字段键名，exit 0。被测入口 bin/fenix_spec.py:131-132 instructions 子命令（tasks 3.2/spec「生成链路零改动」场景） | pass | 0/5 | - |
| code-review-proposal-md-embeds-block | D8 程序化通道一补块：core/code_review.py _proposal_md（:3061，模块级纯函数）生成的 fix-cr-* proposal 文本含 ## Docs Impact 声明块——extract_docs_impact 返回非 None、no_impact 为非空常量理由（含「程序化生成」字样）、两路径数组为空；文本落盘 tmp spec 环境后 lint_docs_impact 零违规（机械 SPEC 落字满足不允许缺块义务，不以名称前缀豁免）。被测入口 core/code_review.py:3061（tasks 1.5/spec「程序化生成的 fix SPEC 自带合规声明块」场景） | pass | 0/5 | - |
| family-fix-proposal-embeds-block | D8 程序化通道二补块：core/pm_engine/family.py FamilyGovernor._ensure_fix_spec_files（_do_legacy_fix_spec_bug_found 派生链 ：1613 经它写盘，f-string 硬编码 proposal 模板）生成的 fix-{parent} proposal.md 含声明块——产物文本 extract_docs_impact 非 None、no_impact 非空、lint_docs_impact 零违规（tmp 项目根 + created 超截止夹具；派单指纹段经 stub state_machine 异常走 fail-open 空串零注入分支）。被测入口 core/pm_engine/family.py:234-249 proposal f-string 模板（tasks 1.5） | pass | 0/5 | - |
| docs-map-knowledge-page-registry | 能力面映射表知识页：spec/knowledge/domains/docs-help/docs-map.md 存在且非空，含「起草时如何用本表填 docs-impact 块」用法段与「纯参考、lint 不消费」边界声明（design D6，tasks 4.1）；文件内引用的 docs/help/ 路径在主树全部真实存在（docs-help 域契约锚点真实存在）；_domain.md 能力页表登记 docs-map 条目。被测入口 spec/knowledge/domains/docs-help/（tasks 4.1/4.2） | pass | 0/8 | - |
| docs-impact-tests-green | 交付物测试套件通过：pytest tests/test_docs_impact.py 全绿（exit 0、输出含 passed；单 -q 形态输出末行 N passed，遵守不并列 -v/-q 的输出断言一致性纪律）。被测入口 tests/test_docs_impact.py（tasks 5.1-5.6/6.1 新建测试文件） | pass | 0/2 | - |

## 本轮场景集变更

当前稳定场景集共 13 个（第 1 轮）。

- 首轮写入 13 个场景

