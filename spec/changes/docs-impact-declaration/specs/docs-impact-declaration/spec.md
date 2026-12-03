# docs-impact-declaration 变更规格

## ADDED Requirements

### Requirement: proposal 文档影响声明块

每个注册日期晚于截止常量（`DOCS_IMPACT_CUTOFF`，见 design D3）的 SPEC，其 proposal.md MUST 含 `## Docs Impact` 段及 fenced yaml 声明块。块内字段：`impacted_docs`（`docs/help/` 下相对路径数组）、`knowledge_pages`（`spec/knowledge/` 下相对路径数组）、`no_impact`（非空理由字符串）。三者 MUST 至少一项实质内容：两项路径数组之一非空，或 `no_impact` 非空。声明为显式义务——确认无文档影响的 SPEC MUST 通过 `no_impact` 落字，不允许缺块。

#### Scenario: 含受影响清单的声明块被接受

- **WHEN** proposal.md 含合法声明块，`impacted_docs` 列出的路径均存在于主树 `docs/help/` 下
- **THEN** `extract_docs_impact` 返回结构化声明（路径数组原样保留），`lint_docs_impact` 返回空违规列表

#### Scenario: 缺块判违规

- **WHEN** 超截止 SPEC 的 proposal.md 不含 `## Docs Impact` 段或声明块
- **THEN** `lint_docs_impact` 返回非空违规，消息指明「缺少 Docs Impact 声明块」并给出补块指引

#### Scenario: 无影响声明被接受

- **WHEN** 声明块两项路径数组为空且 `no_impact` 为非空理由
- **THEN** 提取成功、lint 零违规

#### Scenario: 非法形态判违规

- **WHEN** 声明块三项全空、或 yaml 不可解析、或 `impacted_docs` 含 `docs/help/` 与 `spec/knowledge/` 之外的路径
- **THEN** lint 返回非空违规，逐条列出问题路径与期望形态

#### Scenario: 程序化生成的 fix SPEC 自带合规声明块

- **WHEN** 程序化生成通道（`core/code_review.py` `_proposal_md` 产出的 `fix-cr-*`、`core/pm_engine/family.py` `_do_legacy_fix_spec_bug_found` 产出的 `fix-{parent}`）生成 proposal.md
- **THEN** 产物内置 `## Docs Impact` 声明块，`no_impact` 为非空常量理由（design D8），`extract_docs_impact` 返回非 None、`lint_docs_impact` 零违规；程序化 SPEC 不以名称前缀豁免于本门

### Requirement: docs-impact 晋升 lint 门

`core/pm_engine/promotion.py` `promote_drafted` 的晋升 lint 步骤 MUST 并列第四项 docs-impact 校验（复用 `_lint` fail-open 执行器，fn 名解析自 `core.deliverables` 模块）。存在违规时晋升被拦，违规消息以 `docs-impact 声明 lint 未通过：` 为前缀汇入既有违规通道；该前缀为本文件独立字面量（全库唯一生成点，EventBus 唤醒匹配敏感面）。注册日期早于截止常量的 SPEC MUST 全数豁免（lint 返回空）；`.spec.yaml` 缺 `created` 或不可解析时按未豁免处理。

#### Scenario: 缺块 SPEC 晋升被拦

- **WHEN** 超截止 SPEC 晋升（drafted→ready）且 proposal.md 无声明块
- **THEN** promote 返回 ok=False，violations 含前缀 `docs-impact 声明 lint 未通过：` 的条目，状态保持 drafted

#### Scenario: 截止前注册的存量 SPEC 放行

- **WHEN** `.spec.yaml` `created` 早于 `DOCS_IMPACT_CUTOFF` 的 SPEC 晋升且 proposal.md 无声明块
- **THEN** docs-impact 校验返回空违规，晋升不受本门影响

#### Scenario: lint 执行器异常不阻塞晋升

- **WHEN** lint 函数自身抛出异常（如文件读取故障）
- **THEN** 按 `_lint` 执行器既有语义 WARNING 留痕并放行（fail-open），晋升不被 lint 故障卡死

### Requirement: proposal 模板骨架供给

`schemas/spec-driven/templates/proposal.md` MUST 在既有四段（Why/What Changes/Capabilities/Impact）之后追加 `## Docs Impact` 段与 fenced yaml 骨架（字段与空值注释齐全，起草者填空即合规）；`fenix_spec.py instructions proposal` 返回的 template 字段 MUST 含该骨架。

#### Scenario: 新起草 SPEC 自带骨架

- **WHEN** 经 fenix-new 流程获取 proposal 生成指引
- **THEN** 返回的模板内容含 `## Docs Impact` 段与三字段 yaml 骨架

#### Scenario: 生成链路零改动

- **WHEN** 模板文件更新后调用 `core.spec_gen.instructions`
- **THEN** 无需改 `core/spec_gen.py` 即下发新骨架（模板文件内容即下发体）
