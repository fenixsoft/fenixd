# docs-sync-gates 变更规格

## ADDED Requirements

### Requirement: 起草阶段文档影响义务条目

`skills/fenix-new/SKILL.md` §3.2 交付段强制条目族 MUST 新增文档影响条目，内容约束起草者：①按 `spec/knowledge/domains/docs-help/docs-map.md` 映射认真填写 proposal 的 `## Docs Impact` 声明块，确认无影响时以 `no_impact` 落字；②声明块任一路径数组非空时，tasks MUST 拆出对应文档修订任务并纳入 Deliverables。条目 MUST 引用声明块契约来源（docs-impact-declaration SPEC / 模板骨架），不得复制字段清单（防双源漂移）。

#### Scenario: 交付段含起草义务条目

- **WHEN** 审阅 SKILL.md §3.2 交付段
- **THEN** 存在文档影响条目，条目提及 docs-map.md、`no_impact` 落字义务与「声明非空→tasks 拆文档任务」联动

#### Scenario: 条目不复制字段清单

- **WHEN** 审阅该条目文本
- **THEN** 未复制 impacted_docs/knowledge_pages 字段语义定义，而是指向契约来源（引用而非复述）

### Requirement: 评审阶段确定性核查项

`agents/spec-review.md` 评审维度区 MUST 在平台移植条目（:52）之后新增文档影响核查项，reviewer 对注册日期晚于 `DOCS_IMPACT_CUTOFF`（定义于 `core/deliverables.py`，随前置 docs-impact-declaration 落地）的 SPEC MUST 核查：①`## Docs Impact` 声明块存在且路径真实（与晋升 lint 同判据，纵深防御）；②声明与 tasks 一致——声明非空而 tasks 无对应文档任务视为脱节。处置：文档内可补（补块/修路径/拆任务）=repairable 就地修补；机制性缺失（变更实质影响文档面却整体未声明）=blocking。注册日期早于截止常量的 SPEC（`.spec.yaml` `created`）无块属正常，MUST NOT 因此产生 finding。

#### Scenario: 声明与 tasks 脱节被检出

- **WHEN** SPEC 声明块列出受影响文档，但 tasks.md 无任何文档修订任务
- **THEN** review findings 含 repairable 级 finding（可就地拆任务修补）

#### Scenario: 机制性缺失打回

- **WHEN** SPEC 变更实质影响帮助文档或知识页内容，但 proposal 无声明块且评审者无法就地判断影响范围补全
- **THEN** review findings 含 blocking 级 finding，SPEC 打回补充声明

#### Scenario: 截止豁免不误报

- **WHEN** 被审 SPEC `.spec.yaml` created 早于截止常量且无声明块
- **THEN** 文档影响核查项零 finding

### Requirement: 实现收尾 docs-lint 条件注入

`core/agent_runner/prompt_builder.py` 收尾检查阶段段 MUST 条件注入 docs-lint 自检项：仅当 `scripts/docs_lint.py` 存在于项目根时，收尾 prompt 追加自检条目（命令 `python3 scripts/docs_lint.py`，含「非零退出不得收工」强制措辞，形态对齐既有 selfcheck 注入）；脚本不存在时收尾 prompt MUST 逐字节不变（零注入）。

#### Scenario: lint 脚本在场时注入

- **WHEN** 项目根存在 scripts/docs_lint.py 且构建实现收尾 prompt
- **THEN** 收尾检查段含 docs-lint 自检条目与强制措辞

#### Scenario: lint 脚本缺席时零注入

- **WHEN** 项目根不存在 scripts/docs_lint.py 且构建实现收尾 prompt
- **THEN** 收尾检查段不含任何 docs-lint 相关条目（条件注入先例语义：缺席零注入）

### Requirement: 提示词锚点守卫

`tests/test_docs_sync_prompts.py` MUST 以字符串锚点断言守卫三生效点：SKILL.md 条目短语、spec-review.md 核查项短语、prompt_builder.py 注入哨兵短语。锚点 MUST 取条目中最稳定的语义短语，断言失败时输出期望锚点文本。其中锚点断言用例 MUST 为独立扫描面（只读文件断言字符串，不构造运行时对象）；条件注入行为用例（在场/缺席两态）可构造最小 PromptBuilder 与临时项目根验证注入，不受独立扫描面约束。

#### Scenario: 锚点漂移测试变红

- **WHEN** 任一生效点文件中被断言的锚点短语被移除或改写
- **THEN** 对应测试用例失败，失败消息列出期望锚点与实际文件状态
