# 提案：蒸馏重试台账终局出口

## 背景

知识蒸馏重试台账行（.fenix/todo.md 中的 knowledge-distill 重试行）在蒸馏 run 失败且被判「不重试」后进入欠账态：催办信号（knowledge_distill_retry_stale）每 24 小时落账一次，但台账行没有框架侧终局出口。2026-11-29 复核实测：evo-impl-worktree-preservation-refs 与 evo-scenario-exec-tree-isolation 两交付件的蒸馏欠账自 2026-11-17 登记（提交 55ad46ead）以来 12 天零进展，催办告警 04b824acb6f1/eae941df33c4 持续 handled=False；独立重试队列 .fenix/knowledge-distill-pending.json 为空，唯一自动出口（core/knowledge.py check_retry_ledger_age :1885-1906）依赖 git 历史出现蒸馏产物提交——被判不重试的行永不会有产物提交，自动闭环永不触发，行的出口只剩人工勾选/移除（core/knowledge.py:1583-1585）。

同时，「不重试」判决的归因基础不可靠：本案判决依据 unrecognized_model stderr 归因，而该归因面已被知识页登记为已知瞬态误判面（同日同模型 8 例成功在案）。判决输入错误、无复审通道、无龄期出口，欠账只能靠人工发现并手工勾销。

既有交付边界：evo-fix-distill-retry-ledger-auto-close（已归档）只修假欠账自动闭环与催办去重，范围外明文不自动重试蒸馏；evo-add-distill-retry-ledger-aging（在途已实现）只做龄期展示、72h 升 major 与升级穿透节流，非目标明文不自动处置台账条目。真欠账行的终局出口无任何承接；原承接种子 6033534dfc34 于 2026-11-25 被保留清理删除（删除前已获 worth_spec 背书），本 SPEC 为其重登记与落地。

## 目标

为被判不重试的蒸馏重试台账行提供两个框架侧终局出口：

1. 判决复审改判：台账行登记时以行尾行内注记结构化携带失败归因签名与被拒模型名（登记时刻沿用既有日期节口径，**不写入行内**——行内嵌 ISO 时刻会破坏 `append_todo_line` 的整行幂等去重）；当归因属知识页已登记的已知瞬态误判面（如 unrecognized_model）、被拒模型名与当前 `knowledge.model` 一致，且同蒸馏车道在该行登记日当日存在成功终态 run 证据（`.fenix/runs/` 与 `.fenix/runs/archive/` 的 `knowledge-distiller-*.jsonl` 终态 result 行）时，检查点消费自动把该行改判回可重试，并经既有派发入口 `dispatch_distill_batch` 重派（该入口同步落 pending 台账并交既有 worker 串行消费），改判留痕（todo.md 行内注记 + 项目日志）。改判幂等：同一行至多改判一次，pending 已有对应批次时不重复派发。
2. 龄期封顶挂起：被判不重试且无自动重试路径（pending 队列无对应批次）的欠账行，龄期超过阈值（默认 14 天）自动转 suspended：停止催办发射，台账行保留并注记挂起时刻；人工复位（移除挂起注记）后重新计入催办，人工勾销后自然停发。

## 非目标

- 不自动重试蒸馏本体（归档件范围外条款继续成立；改判只是把行重新交回既有 pending 队列消费机制，继承其既有节流）。
- 不改动催办信号发射与 major 升级机制（在途 evo-add-distill-retry-ledger-aging 覆盖面维持）。
- 不改动知识蒸馏车道本身的产出流程与知识页范围约束。

## 交付物

- core/knowledge.py：台账行登记注记（归因签名 + 被拒模型名）、蒸馏成功终态行扫描辅助、check_retry_ledger_age 消费点扩展（改判复审、龄期封顶挂起）。
- tests/test_distill_retry_ledger_terminal_exit.py：终局出口两组机制单测。

## 验收

1. 登记不重试行时台账行带失败归因签名（含被拒模型名）注记，且不破坏既有整行去重（同一失败形态重复登记不新增行）；归因属已知瞬态面、同车道登记日当日存在成功终态 run 证据、且被拒模型名与当前 `knowledge.model` 一致时，检查点消费自动改判并经既有派发入口重排（pending 台账同步落盘），改判后旧行勾选并注记留痕；双证据缺一、模型不一致或 pending 已有对应批次时不改判、不重复派发；同一行至多改判一次。
2. 无自动重试路径（pending 无相交批次）的欠账行龄期超阈值后停止催办、转 suspended 并留痕；人工复位（移除挂起注记）后重新计入催办，人工勾选/移除行后自然停发。
3. 归因不属已知瞬态面的行不受改判影响（保守反例）；成功证据缺失/不可读、模型未配置或提取不到时同样不改判（fail-open 保守侧）。
4. `cause=`/`adjudicated=`/`suspended=` 注记不参与勾选/移除判定，行名解析与既有产物自动闭环不变。
