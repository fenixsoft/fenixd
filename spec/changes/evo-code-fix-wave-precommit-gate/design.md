## 现状

- 波次是 agent 侧语义：agents/code-fix.md 定义波次派发（:55-59，wave_cap 由 core/code_fix.py:2552 wave_cap_for_groups 分档、prompt_builder.py:2586-2605 注入）；提交契约「先 commit 再验证」（:44-49）明令验证不阻塞 commit；收尾一次性定向验证在 :123-125（tsc --noEmit/定向 pytest），并明令禁全量回归套件。
- 失败形态：一周 5+ 次回归/收尾重试均为 .test 文件受损（符号迁移未同步导入、夹具过期），留档 fix-reg-failures-regression-*.json 三份均 fallback_full=true。
- 框架内无任何波前门禁（grep 零命中）；链级回归在 run 完成后（core/code_fix.py:8140）。
- 关键事实：fenix-desktop tsconfig.json include 为 ["src"] 不含 .test/——tsc --noEmit 对 .test 失败无效，11-28 三处失败全在 .test 文件。

## 方案

1. 修订 agents/code-fix.md 提交契约段：在「先 commit 再验证」语义中插入例外——每组 commit 前置「触碰面定向校验」（.test 对应物 esbuild bundle 加 node），写成 MUST 条款并保持「廉价、秒级、当场修复」措辞；收尾验证不阻塞与全量回归禁令原文保留。
2. 契约渲染链路无需改 python：条款走模板注入（与 429 条款同机制，按次读盘即生效）。
3. 测试以契约文本断言为主（形态参照 tests/test_code_review.py 对 429 throttle 条款的文本断言），另加 wave_cap 注入回归断言。

## 风险与对策

- 契约条款被 agent 忽略（软约束）：条款写成 MUST 并与 429 条款同位注入；链级回归仍是最终兜底（回归从未进 main 的记录佐证兜底有效）。
- 定向校验误伤或变慢（.test 依赖公共夹具）：限定本组触碰文件对应物、秒级预期；超时跳过留痕不阻塞提交，措辞写入契约。