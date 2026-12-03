# 文档影响同步闸门

<!-- knowledge: capability=docs-impact-gates rev=2
     sources=spec/changes/docs-sync-gates -->

文档影响声明（`## Docs Impact` 声明块）的同步保障机制：在起草、评审、收尾三个必经节点各设一道机器强制的确定性动作，使声明质量与执行闭环不依赖起草者自觉。

## 规则

- **起草义务（第一道防线）**：proposal 的声明块按 docs-map.md（能力面→帮助文档映射表）逐篇核对后填写；确认无影响时以 `no_impact` 落字，不得留空壳。声明块任一路径数组非空时，tasks 必须拆出对应文档修订任务并纳入 Deliverables。条目只引用声明块契约来源（docs-impact-declaration SPEC 与模板骨架），不复制字段清单——格式契约唯一源在其专属 SPEC，复制必漂移。
- **评审核查（第二道防线、硬闸）**：对注册日期晚于 `DOCS_IMPACT_CUTOFF` 的 SPEC，reviewer 必查①声明块存在且所列路径真实（与晋升 lint 同判据，纵深防御）；②声明与 tasks 一致——声明任一路径数组非空而 tasks 无对应文档修订任务视为脱节。处置沿用既有 severity：文档内可补（补块/修路径/拆任务）判 `repairable` 就地修补，机制性缺失（变更实质影响文档面却整体未声明且评审者无法就地补全）判 `blocking` 打回。不新增 severity 枚举，reviewer 结果契约不变。
- **收尾自检（反馈环提前）**：实现收尾 prompt 在 `scripts/docs_lint.py` 于项目根在场时条件注入 docs-lint 自检项，命令 `python3 scripts/docs_lint.py`，非零退出不得收工；脚本缺席时零注入（收尾 prompt 逐字节不变）。在场判定以 project_root 为基准，不依赖进程 cwd。注入条目是独立自检项，不进入 `quality-gates.json` 的 gate-id 全集（保持 full-suite / frontend-build / interaction-contract 三项）。docs-lint 无独立硬门——脚本随 full-suite 门全量运行，收尾注入只把反馈环从 CI 提前到收工时刻。
- **截止豁免**：`.spec.yaml` `created` 早于 `DOCS_IMPACT_CUTOFF` 的存量 SPEC 无声明块属正常，核查项零 finding；豁免判定与晋升 lint 同源，不另立口径。
- **守卫锚点**：三生效点文件（SKILL 交付段条目、spec-review 评审维度条目、prompt_builder 注入哨兵）各由守卫测试断言稳定语义短语，任一短语被移除或改写即对应用例变红并在失败消息中列出期望锚点。锚点断言用例为独立扫描面（只读文件断言字符串，不构造运行时对象）；条件注入行为另有在场/缺席两态用例在临时项目根上验证。

## 关键行为

- **只挡结构不判语义（lint 面）**：晋升 lint 负责声明块存在性与路径存在性；「映射找没找全」「声明覆盖是否到位」是判断题，归评审维度。声明↔tasks 一致性没有机械 lint——路径字符串可合理出现在语境句而非任务条目，文本匹配误报高；文件级闭环由两层硬门兜底（Deliverables 收工门以文件粒度对账、tasks checkbox 完成门保证任务被做），评审维度只兜「拆分是否到位」。
- **动态注入不落静态模板**：docs-lint 收尾条目归 `prompt_builder.py` 动态段，不写入 `agents/implementer.md` 静态模板，避免双源漂移。
- **失败模式与拦截位**：①空壳块——路径存在但找错篇目，声明形同虚设；②声明-tasks 脱节——声明了文档却未拆修订任务；③截止豁免误报——对早于截止常量的存量 SPEC 强求声明块。前两者由评审核查拦截，第三者由豁免语义排除。
- **覆盖边界**：SKILL 条目仅对装载 fenix-new skill 的会话生效（低成本起草前置防线，覆盖面有限）；评审维度才是硬闸。对既有 SPEC 审阅无追溯义务。

## 代码锚点

- 主实现：`core/agent_runner/prompt_builder.py`（`_docs_lint_section` 条件注入收尾自检项）
- 单源符号：`core/deliverables.py:DOCS_IMPACT_CUTOFF`、`core/deliverables.py:lint_docs_impact`、`scripts/docs_lint.py:main`
- 生效点：`skills/fenix-new/SKILL.md`（§3.2 交付段起草义务条目）、`agents/spec-review.md`（评审维度文档影响核查项）
- 守卫测试：`tests/test_docs_sync_prompts.py`

## 溯源

- 2026-12-04 docs-sync-gates（spec/changes/docs-sync-gates/） — 新建本页：文档影响声明三闸门机制（起草义务/评审核查/收尾 docs-lint 注入）、判据与失败模式、截止豁免语义；同日蒸馏校订（当前态措辞与守卫扫描面规则补全）
