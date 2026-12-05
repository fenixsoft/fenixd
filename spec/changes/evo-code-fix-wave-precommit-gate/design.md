## 现状

- 波次是 agent 侧语义：agents/code-fix.md 定义波次派发（:55-59，wave_cap 由 core/code_fix.py:2644 wave_cap_for_groups 分档、core/agent_runner/prompt_builder.py:2682-2706 注入）；提交契约「先 commit 再验证」（:44-49）明令验证不阻塞 commit；收尾一次性定向验证在 :123-125（tsc --noEmit/定向 pytest），并明令禁全量回归套件。
- 失败形态：一周 5+ 次回归/收尾重试均为 .test 文件受损（符号迁移未同步导入、夹具过期），留档 fix-reg-failures-regression-*.json 三份均 fallback_full=true。
- 框架内无任何波前门禁（grep 零命中）；链级回归由 core/regression.py 的 run_regression 承担、在批收尾调用（core/code_fix.py:2664-2667、8289）。
- 关键事实：fenix-desktop tsconfig.json include 为 ["src"] 不含 .test/——tsc --noEmit 对 .test 失败无效，11-28 三处失败全在 .test 文件。

## 方案

1. 修订 agents/code-fix.md 提交契约段：在「先 commit 再验证」语义中插入例外——每组 commit 前置「触碰面定向校验」（.test 对应物 esbuild bundle 加 node），写成 MUST 条款并保持「廉价、秒级、当场修复」措辞；收尾验证不阻塞与全量回归禁令原文保留。修订须同时写明四点边界，防与既有条款冲突：
   - **对应物映射约定**：.test 对应物以同名同目录（`<name>.test.ts(x)`）优先，触碰文件被测试 import 时一并纳入（import 反查为补充）；无命中即按「无对应物」跳过。
   - **执行者**：前置校验由 orchestrator（串行路径为本人、并行路径为收组方）逐组执行；子代理「MUST NOT 自行验证/提交」边界不变。
   - **与「MUST NOT 逐条验证」划界**：收尾「验证（一次，提交后）」的逐条验证禁令指收尾验证不做逐条重复；波前按组校验属「提交门内自检」，不属该禁令与「验证不阻塞 commit」所指的「验证」范畴——条款中显式写明，防两条 MUST 相向的执行歧义。
   - **环境缺失跳过**：校验工具不可用（esbuild/node_modules 缺失）→ 跳过并留痕、不现场安装依赖（与收尾验证既有条件跳过先例同款）。
2. 契约渲染链路无需改 python：条款走模板注入（与 429 条款同机制，按次读盘即生效——core/agent_runner/prompt_builder.py:2633 每次派发从盘加载 agents/code-fix.md、缺失 fail-fast）。契约模板由批车道与 fastlane 轻量修复车道共用（core/pm_engine/verification/fastlane.py:16、902）；条款按组粒度表述，fastlane 单组任务天然退化为单组校验，无需分叉。
3. 测试以契约文本断言为主（形态参照 tests/test_code_review.py 对 429 throttle 条款的文本断言），另加 wave_cap 注入回归断言。

## 风险与对策

- 契约条款被 agent 忽略（软约束）：条款写成 MUST 并与 429 条款同位注入；链级回归仍是最终兜底（回归从未进 main 的记录佐证兜底有效）。
- 定向校验误伤或变慢（.test 依赖公共夹具）：限定本组触碰文件对应物、秒级预期；超时跳过留痕不阻塞提交，措辞写入契约。