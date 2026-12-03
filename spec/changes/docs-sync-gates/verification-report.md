# 验证报告：docs-sync-gates

> ⚠️ 本报告由框架于 2026-12-03T16:24:36Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-03T16:24:18.172322+00:00+run-result@mtime1796315066351291872

## 结论：✅ 通过（verified）

**状态：verified — 9/9 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 9/9 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 9 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 1.20M |
| 本链增量 Token（输出） | 0.02M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| skill-drafting-entry-present | 起草闸门：skills/fenix-new/SKILL.md §3.2 交付段含文档影响起草义务条目——docs-map.md 映射引用、no_impact 落字义务、Docs Impact 声明块名，且条目位于 platform-port 可观测性条目附近（tasks.md 1.1：platform-port 条目 :311 旁）。出处：skills/fenix-new/SKILL.md:311（platform-port 条目）、spec/changes/docs-sync-gates/tasks.md:20 | pass | 0/2 | - |
| skill-entry-references-contract | 起草条目引用契约来源不复述（design D1）：条目窗口含 docs-impact-declaration SPEC 或模板骨架引用；未复制字段清单（窗口内无 yaml fence 定义块，提及字段名不判复制）。出处：spec/changes/docs-sync-gates/design.md D1、spec/changes/docs-sync-gates/specs/docs-sync-gates/spec.md「条目不复制字段清单」Scenario | pass | 0/2 | - |
| spec-review-doc-impact-entry | 评审闸门：agents/spec-review.md 评审维度区含文档影响核查项——声明块存在+路径真实、声明与 tasks 一致（窗口含 tasks 联动）、DOCS_IMPACT_CUTOFF 截止豁免语义、repairable/blocking 处置，且条目位于平台移植条目之后（tasks.md 2.1）。出处：agents/spec-review.md:52（平台移植条目）、core/deliverables.py:3633（DOCS_IMPACT_CUTOFF） | pass | 0/2 | - |
| prompt-builder-injection-sentinel | 收尾闸门：core/agent_runner/prompt_builder.py 含 docs-lint 条件注入哨兵——project_root 与 docs_lint.py 同行的在场判定（禁 cwd 相对）、python3 scripts/docs_lint.py 命令、「非零退出不得收工」强制句；静态模板 agents/implementer.md 零污染（tasks.md 3.2 不落静态模板）。出处：core/agent_runner/prompt_builder.py:1403-1426（收尾段）、:1005-1030（条件注入先例）、:1512（_selfcheck_section 措辞） | pass | 0/2 | - |
| gate-id-set-unchanged | 注入不侵蚀质量门禁全集（design D3）：prompt_builder.py 的 quality-gates.json gate-id 全集段保持 full-suite / frontend-build / interaction-contract 三项，枚举段不含 docs-lint 第 4 项。出处：core/agent_runner/prompt_builder.py:1419（gate-id 全集措辞，实现前基线已存在） | pass | 0/2 | - |
| guard-tests-green | 守卫测试全绿（tasks.md 5.1/5.2 验收）：pytest tests/test_docs_sync_prompts.py 退出 0 且有用例通过——锚点断言用例（独立扫描面）与条件注入行为两态用例（tmp 项目根有/无 docs_lint.py）同门。仅 -q 不并列 -v（pytest 9 陷阱）。出处：spec/changes/docs-sync-gates/tasks.md:40-41 | pass | 0/2 | - |
| guard-test-structure | 守卫测试覆盖三生效点与两态行为（design D5 / tasks.md 5.1-5.2）：tests/test_docs_sync_prompts.py 点名三个被守卫文件、含期望锚点失败消息构造、含临时项目根两态行为夹具（tmp + docs_lint.py）、以读文件字符串断言构成独立扫描面。出处：spec/changes/docs-sync-gates/design.md D5、tests/test_task_artifact_ownership.py（先例） | pass | 0/2 | - |
| knowledge-page-created-registered | 知识沉淀（tasks.md 4.1/4.2）：spec-lifecycle 域新建 docs-impact-gates.md——元信息头（knowledge: capability=）、三闸门机制叙事（起草/评审/收尾）、三生效点锚点、失败模式（空壳块/截止豁免）、溯源段；_domain.md 能力页表登记条目。结构对齐 platform-port-observability-checklist.md 先例（design D6）。出处：spec/knowledge/domains/spec-lifecycle/platform-port-observability-checklist.md:3（元信息头先例） | pass | 0/2 | - |
| docs-lint-clean-on-tree | 第三闸门非空转（tasks.md 6.1）：主树 scripts/docs_lint.py 在场且独立运行对全库零违规（输出 docs lint: OK、退出 0）——收尾注入的命令在验证树可真跑，docs/help 无劣化。出处：scripts/docs_lint.py:main（OK/违规输出契约）、spec/knowledge/domains/docs-help/docs-lint.md（能力页） | pass | 0/2 | - |
