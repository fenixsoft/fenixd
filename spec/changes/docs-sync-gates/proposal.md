# docs-sync-gates

## Why

五层文档同步机制的闸门层。docs-impact-declaration SPEC 落地后，proposal 携带机械可查的 `## Docs Impact` 声明块且晋升门校验其结构与路径存在性，但声明质量与执行闭环仍依赖自觉：

- 起草者可能按模板填了空壳块（路径存在但找错篇目），或声明非空却未在 tasks 中拆出对应文档任务——「声明了没改」由此漏网；
- 评审阶段 reviewer 提示词没有任何文档影响核查维度，声明块对评审者不可见；
- 实现收尾阶段 implementer 无 docs-lint 自检项，文档修订引入断链/锚点漂移要等 CI full-suite 才暴露，反馈环过长。

机制判据「谁在什么时候被机器强制」：本 SPEC 把文档同步从记忆性义务变成起草、评审、收尾三个必经节点的确定性动作。承接既有先例：platform-port-observability-checklist 的双生效点模式（起草义务 + 评审维度同款条目）、impl-result-selfcheck 的收尾注入模式（条件注入 + 非零不得收工）。

## What Changes

- `skills/fenix-new/SKILL.md` §3.2 交付段（:309-319 强制条目族）新增起草义务条目：proposal 声明块按 docs-map.md 认真填写（无影响也须落字）、声明非空时 tasks 必含对应文档修订任务。
- `agents/spec-review.md` 评审维度区（:52 平台移植条目之后）新增确定性核查项：声明块缺失或路径不存在、声明与 tasks 脱节（声明了文档却无对应任务）——文档内可补=repairable 就地修补，机制性缺失=blocking。
- `core/agent_runner/prompt_builder.py` 收尾检查段（:1403-1426）条件注入 docs-lint 自检项：`scripts/docs_lint.py` 在场才注入（对齐 :1005-1030 条件注入先例，缺席零注入），命令 `python3 scripts/docs_lint.py` 非零退出不得收工；脚本本身由 expand-help-docs-coverage-ux SPEC 提供（本 SPEC 依赖链位于其之后，实现时脚本已存在）。
- 知识沉淀：spec-lifecycle 域新增 `docs-impact-gates.md`（三闸门机制页）。
- 守卫测试 `tests/test_docs_sync_prompts.py`：字符串锚点断言（task-artifact-ownership-gate 先例），防止双生效点漂移。

## Capabilities

### New Capabilities

- docs-sync-gates：文档影响声明的评审门与收尾自检（起草义务、评审核查、收尾注入三生效点）。

## Impact

- 受影响：skills/fenix-new/SKILL.md（§3.2 新条目）、agents/spec-review.md（评审维度新条目）、core/agent_runner/prompt_builder.py（收尾段条件注入）、spec/knowledge/domains/spec-lifecycle/（新知识页 + 域索引）。
- 不受影响：晋升 lint 链（promotion.py 零改动，四项 lint 维持 docs-impact-declaration 形态）；reviewer 结果契约与 severity 枚举（沿用既有值，不新增枚举）；implementer 静态模板 agents/implementer.md（动态契约细节归注入，不落静态模板，防双源漂移）。
- 前置依赖：docs-impact-declaration（声明块格式契约）；expand-help-docs-coverage-ux（docs_lint.py 脚本体）。
- 运行时无迁移；对既有 SPEC 审阅无追溯义务。

## Docs Impact

```yaml
impacted_docs: []
knowledge_pages:
  - spec/knowledge/domains/spec-lifecycle/_domain.md
no_impact: ""
```

（本 SPEC 自身即受前置 docs-impact-declaration 的声明门覆盖：knowledge_pages 登记被修改的域索引页；新增的 `docs-impact-gates.md` 为该 SPEC 的 Deliverable，晋升时尚未落盘故不列入声明路径——晋升 lint 只接受主树已存在的路径。）
