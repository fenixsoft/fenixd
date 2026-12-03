# Design — docs-sync-gates

## Context

闸门层给触发层补牙齿。生效面三处：起草（skills/fenix-new/SKILL.md §3.2 :309-319 强制条目族）、评审（agents/spec-review.md 评审维度区 :39-52，平台移植条目在 :52）、收尾（core/agent_runner/prompt_builder.py 收尾检查阶段段 :1403-1426；条件注入先例 :1005-1030；selfcheck 措辞形态 _selfcheck_section :1512）。声明块契约由前置 SPEC docs-impact-declaration 提供（模板骨架 + 晋升 lint）；docs_lint.py 由 expand-help-docs-coverage-ux 提供（依赖链在本 SPEC 之前）。

## Goals / Non-Goals

- Goals：三个必经节点各落一个确定性文档动作；守卫测试防双生效点漂移；知识沉淀。
- Non-Goals：新增 severity 枚举（沿用 blocking/repairable/note）；新增机械 lint（判断型核查归评审）；修改晋升链与 Deliverables 语义；追溯存量 SPEC。

## Decisions

### D1 双生效点复用 platform-port 形态，条目引用契约不复述契约

起草条目与评审核查项措辞对齐 platform-port-observability-checklist 先例形态（SKILL §3.2 交付段条目 + spec-review 评审维度条目），但两者都只引用「`## Docs Impact` 声明块（格式契约见 docs-impact-declaration SPEC 与模板骨架）」与 docs-map.md，不复制字段清单。格式契约唯一源=前置 SPEC 的 spec.md + 模板骨架；复制字段必漂移。

- Alternatives：把核查逻辑写成 core 机械 lint——弃，声明质量与 tasks 覆盖是判断题（D4）；只改 SKILL 不改评审——弃，platform-port 双生效点的全部意义即起草漏掉时评审兜底。

### D2 severity 沿用既有判定标准

文档内可补=repairable（补块、修路径、tasks 拆文档任务，评审者可就地修补或标注）；机制性缺失=blocking（变更实质影响文档面却整体未声明且评审者无法替作者判断影响范围）。与 platform-port 处置逐字一致，不发明新档位。reviewer 结果契约（status∈{approved,repaired,rejected}、findings.severity）零改动。

### D3 收尾注入：条件注入 + 非零不得收工，不建新硬门

`prompt_builder.py` 收尾检查阶段段（:1403-1426 构建函数内）加条件注入：仅当 `scripts/docs_lint.py` 存在时追加自检项，形态对齐 :1005-1030 条件注入先例（脚本缺席时 prompt 逐字节不变）与 :1512 `_selfcheck_section` 措辞（命令 + 「非零退出不得收工」强制句）。命令 `python3 scripts/docs_lint.py`。不新增独立硬门：docs_lint 已有 pytest full-suite 包装（P2 交付），注入只把反馈环从 CI 提前到收工时刻。存在性判定 MUST 以 `self._pm.project_root / "scripts" / "docs_lint.py"` 为基准（与 :1300、:1460 等项目级路径解析同源），MUST NOT 依赖进程 cwd；注入条目是独立自检项，MUST NOT 作为 `quality-gates.json` 的 gate-id（该文件 gate-id 全集保持 3 项不变），实现可与 `_selfcheck_section` 同处追加。

### D4 声明↔tasks 对账归评审判断，不建新 lint

「声明了文档却没拆任务」机械上只能查 tasks 文本含路径字符串，误报高（路径可合理出现在语境句而非任务）；文件级闭环已有两层硬门兜底——Deliverables 收工门保证声明文档最终以文件粒度对账，tasks checkbox 完成门保证任务被做。剩余的「覆盖是否到位」是语义判断，归评审维度条目。

### D5 守卫测试 = 字符串锚点独立扫描面

`tests/test_docs_sync_prompts.py` 对三个文件各断言一组关键短语（SKILL 条目短语、spec-review 条目短语、prompt_builder 注入哨兵短语）。先例：task-artifact-ownership-gate。锚点短语选取原则：取条目中最稳定的语义短语（非整句），漂移时测试红并输出期望锚点。其中锚点断言用例是**独立扫描面**——不 import 被 mock 的运行时，只读文件断言字符串，故对提示词措辞回归提供最小但确定性的防漂移；条件注入行为用例（task 5.2）另在临时项目根上构造最小 PromptBuilder 验证在场/缺席两态，两者同文件但扫描面不同。

### D6 知识页落 spec-lifecycle 域，与 platform-port 先例平行

`docs-impact-gates.md` 结构对齐 platform-port-observability-checklist 知识页：机制（三闸门）/判据（谁在何时被机器强制）/两生效点+注入点/失败模式（空壳块、脱节、截止豁免误报）。知识页是长期真相源；SKILL.md 条目是会话内提醒——知识页条目不因 SKILL 改版失效。

## Risks / Trade-offs

- [评审条目对截止豁免 SPEC 误报（无块即打回）] → 条目措辞显式含豁免语义（`.spec.yaml` created 早于 DOCS_IMPACT_CUTOFF 的 SPEC 无块属正常）。
- [prompt_builder 注入点随重构漂移] → 守卫测试锚定注入哨兵短语；构建函数改动时测试先行红。
- [SKILL.md 条目仅对装载该 skill 的会话生效] → 双生效点中评审维度才是硬闸；SKILL 条目是低成本的起草前置防线，接受其覆盖面局限（与 platform-port 同构）。

## Migration Plan

1. SKILL.md 与 spec-review.md 条目（纯文本增量）。
2. prompt_builder 条件注入 + 守卫测试（脚本缺席环境零行为变化）。
3. 知识页 + 域索引登记。

## Open Questions

- 无。
