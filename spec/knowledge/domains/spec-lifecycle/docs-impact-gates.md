# 文档影响同步闸门

<!-- knowledge: capability=docs-impact-gates rev=1
     sources=spec/changes/docs-sync-gates -->

文档影响声明从「声明块格式门」升级为「起草—评审—收尾」三节点同步闸门：声明质量与执行闭环不再依赖起草者自觉。

## 规则

- **起草义务（第一道防线）**：`## Docs Impact` 声明块按能力面→帮助文档映射表 docs-map.md 逐篇核对后填写；确认无影响时以 `no_impact` 落字，不得留空壳。声明块任一路径数组非空时，tasks MUST 拆出对应文档修订任务并纳入 Deliverables。条目只引用声明块契约来源（docs-impact-declaration SPEC 与模板骨架），不复制字段清单——格式契约唯一源在前置 SPEC，复制必漂移。
- **评审核查（第二道防线、硬闸）**：对注册日期晚于 `DOCS_IMPACT_CUTOFF` 的 SPEC，reviewer 核查①声明块存在且所列路径真实（与晋升 lint 同判据，纵深防御）；②声明与 tasks 一致——声明任一路径数组非空而 tasks 无对应文档修订任务视为脱节。处置沿用既有 severity：文档内可补（补块/修路径/拆任务）判 `repairable` 就地修补，机制性缺失判 `blocking` 打回。不新增 severity 枚举、不改 reviewer 结果契约。
- **收尾自检（反馈环提前）**：实现收尾 prompt 条件注入 docs-lint 自检项，命令 `python3 scripts/docs_lint.py`，非零退出不得收工。脚本 `scripts/docs_lint.py` 不在场时零注入（prompt 逐字节不变）。该条目是独立自检项，不是 `quality-gates.json` 的 gate-id（gate-id 全集保持 3 项）。
- **截止豁免**：`.spec.yaml` `created` 早于 `DOCS_IMPACT_CUTOFF`（定义于 `core/deliverables.py`）的存量 SPEC 无声明块属正常，核查项零 finding；豁免判定与晋升 lint 同源，不另立口径。
- **判据「谁在何时被机器强制」**：起草节点由 fenix-new 流程的强制条目约束；评审节点由 spec-review 的确定性核查项约束（对起草漏网兜底）；收尾节点由 prompt 注入的 docs-lint 命令约束。三节点措辞同源短语，守卫测试锚定，防双生效点漂移。

## 关键行为

- **只挡结构不判语义**：晋升 lint 负责声明块存在性与路径存在性；「映射找没找全」「声明覆盖是否到位」是判断题，归评审维度条目。不为声明↔tasks 一致性新建机械 lint（路径字符串出现在语境句的误报率高），文件级闭环已由 Deliverables 收工门与 tasks checkbox 完成门兜底。
- **动态注入不落静态模板**：docs-lint 收尾条目归 `prompt_builder.py` 动态段，不写入 `agents/implementer.md` 静态模板，避免双源漂移；脚本缺席环境行为零变化（条件注入先例语义）。
- **失败模式**：①空壳块——路径存在但找错篇目，声明形同虚设；②声明-tasks 脱节——声明了文档却未拆修订任务，「声明了没改」漏网；③截止豁免误报——对早于截止常量的存量 SPEC 强求声明块。三者分别在评审核查与豁免语义中被拦截/排除。
- **追溯边界**：对既有 SPEC 审阅无追溯义务；D5 守卫锚点指三生效点文件中的稳定语义短语，任一短语被移除或改写即测试红。

## 代码锚点

- 主实现：`core/agent_runner/prompt_builder.py`（`_docs_lint_section` 条件注入收尾自检项）
- 单源符号：`core/deliverables.py:DOCS_IMPACT_CUTOFF`、`core/deliverables.py:lint_docs_impact`、`scripts/docs_lint.py:main`
- 生效点：`skills/fenix-new/SKILL.md`（§3.2 交付段起草义务条目）、`agents/spec-review.md`（评审维度文档影响核查项）
- 守卫测试：`tests/test_docs_sync_prompts.py`

## 溯源

- 2026-12-04 docs-sync-gates（spec/changes/docs-sync-gates/） — 新建本页：文档影响声明三闸门机制（起草义务/评审核查/收尾 docs-lint 注入）、判据与失败模式、截止豁免语义
