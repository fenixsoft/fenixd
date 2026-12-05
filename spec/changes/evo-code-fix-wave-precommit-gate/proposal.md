## 背景与动机

fenix-desktop code-fix 修复链一周内 5+ 次同型回归重试（11-22 162d1c8、11-25 2d345e1、11-26 053da8b、11-27 049aeff/fe99ed7/3ed5f6d、11-28 18470e6/e240b0c），失败均为波次条目改动了测试所依赖的符号/夹具（如常量迁 keys.ts 未同步改测试导入），错误积累到链级回归或收尾验证才暴露，每次代价一轮补修提交加 run 轮次（11-28 追加 run code-fix-1795801988 实测 $0.61/30 turns）。现行契约「先 commit 再验证、验证不阻塞 commit」（agents/code-fix.md:44-49）使波内无任何廉价校验；链级回归（core/regression.py 的 run_regression，由 code-fix 批收尾调用）挡在事后。

## 目标

1. 修订 code-fix 契约：每组 commit 前置廉价定向校验——对本组触碰文件对应的 .test/*.test.ts 执行 esbuild bundle 加 node 直跑（秒级），失败当场修复后再提交。
2. 承重件是定向 esbuild+node 校验而非 tsc --noEmit（项目 tsconfig include 通常不含 .test/，11-28 三处失败全在 .test 文件，纯 tsc 对本案无效）；无 .test 对应物的组跳过。
3. 保持现行语义边界：收尾一次性验证仍不阻塞 commit；「MUST NOT 跑全量回归套件——回归由框架负责」不变。

## 非目标

不在框架 python 层加波间强制门禁（波次提交是 agent 侧行为，框架插点不可行）；不改链级回归与定向重试循环；项目 verify.yaml 回归命令的文件级过滤属回归映射缺口条目联动，不在本 SPEC。

## 验收口径

- 契约文本含波前定向校验 MUST 条款、无 .test 跳过条款，收尾验证不阻塞与全量回归禁令原文保持。
- 现有 wave_cap 分档注入与契约渲染测试全绿。