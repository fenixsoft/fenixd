# 能力：knowledge-distill-retry-ledger（蒸馏重试台账终局出口）

## 概述

蒸馏重试台账记录蒸馏 run 失败后的欠账行（登记于 .fenix/todo.md），由 check_retry_ledger_age（core/knowledge.py）周期消费：催办发射、major 升级、以及既有自动出口——git 历史出现蒸馏产物提交时自动勾销。本能力为被判不重试的行补两个终局出口：判决复审改判与龄期封顶挂起。

## 规则

- R1 台账行登记时 MUST 以行尾行内 HTML 注释结构化携带失败归因签名与被拒模型名（stderr 尾部形态标识，如 `cause=unrecognized_model model=glm-5.3-flash`；无识别签名记 `cause=unknown`）。注记 MUST NOT 携带 ISO 登记时刻（登记时刻沿用行归位日期节口径），MUST NOT 破坏 `append_todo_line` 的整行精确幂等去重、行名解析与既有勾选/移除语义。
- R2 归因签名属知识页已登记的已知瞬态误判面（模块常量 `TRANSIENT_MISATTRIBUTION_CAUSES`，来源 spec/knowledge/domains/knowledge-atlas/knowledge-distill-pipeline.md 与 run-resilience/cli-stderr-noise-filtering.md）、被拒模型名与当前 `knowledge.model` 一致、且同蒸馏车道在该行登记日期节当日存在成功终态 run 证据（`.fenix/runs/` 与 `.fenix/runs/archive/` 的 `knowledge-distiller-*.jsonl` 中 `timestamp` 落在登记日窗的 result 终态行）时，检查点消费 MUST 把该行改判回可重试并经既有派发入口 `dispatch_distill_batch` 重派（该入口同步落 .fenix/knowledge-distill-pending.json，继承 `_gate_distill` 门控与 worker 串行消费），改判动作留痕（todo.md 行内注记 + 项目日志）；双证据缺一 MUST NOT 改判。改判 MUST 幂等：带 `adjudicated=<日期>` 注记的行不再改判；pending 台账已存在与行内归档名相交的批次时 MUST NOT 重复派发。
- R3 被判不重试且 pending 台账无与行内归档名相交批次的欠账行，龄期超过 `RETRY_SUSPEND_AFTER`（默认 14 天）MUST 转 suspended：以行尾 `suspended=<日期>` 注记留痕、停止催办发射；suspended 行 MUST NOT 参与改判、催办、fingerprint 与升级判定。人工移除 suspended 注记后重新计入催办（行文本变化触发 fingerprint 变化），人工勾选/移除后自然停发。改判复审 MUST 先于挂起判定执行。
- R4 归因不属已知瞬态面的行不适用 R2 改判（保守侧：宁欠账不误重派）；成功证据缺失/不可读、模型名不一致、模型未配置或提取不到时同样 MUST NOT 改判（fail-open 保守侧）。
- R5 改判、挂起、复位三类状态迁移 MUST 全部留痕（todo.md 行内注记 + 项目日志）。
- R6 新增读取路径（run 产物扫描、pending 台账、todo.md 注记解析）MUST fail-open：异常/缺失/损坏时按「无证据/无批次/不改判」收口，不阻塞既有 300s 检查点与既有自动闭环。

## 交互

- 与 evo-fix-distill-retry-ledger-auto-close：假欠账（产物提交已在、行未勾）自动闭环继续优先执行（改判复审在其后）；行被自动勾选后自然退出改判/挂起视野。
- 与 evo-add-distill-retry-ledger-aging：龄期展示、72h 升 major、升级穿透节流继续有效；suspended 行不参与催办发射与升级判定。
