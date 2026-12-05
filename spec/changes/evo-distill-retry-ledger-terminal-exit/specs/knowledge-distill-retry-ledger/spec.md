# 能力：knowledge-distill-retry-ledger（蒸馏重试台账）

## 概述

蒸馏重试台账记录蒸馏 run 失败后的欠账行（登记于 .fenix/todo.md），由 check_retry_ledger_age（core/knowledge.py）周期消费：催办发射、major 升级、以及唯一自动出口——git 历史出现蒸馏产物提交时自动勾销。本能力为被判不重试的行补终局出口。

## 规则

- R1 台账行登记时 MUST 以行内注记结构化携带失败归因签名（stderr 尾部形态标识，如 unrecognized_model）与登记时刻，注记不破坏人工可读与既有勾选语义。
- R2 归因签名属知识页已登记的已知瞬态误判面、且同模型在登记时刻之后存在成功 run 证据时，检查点消费 MUST 把该行改判回可重试并重入 .fenix/knowledge-distill-pending.json 队列，改判动作留痕；双证据缺一 MUST NOT 改判。
- R3 被判不重试且 pending 队列无对应批次的欠账行，龄期超过封顶阈值（默认 14 天）MUST 转 suspended：停止催办发射、注记挂起时刻；人工复位后重新计入催办，人工勾选/移除后自然停发。
- R4 归因不属已知瞬态面的行不适用 R2 改判（保守侧：宁欠账不误重派）。
- R5 改判、挂起、复位三类状态迁移 MUST 全部留痕（todo.md 行内注记 + 项目日志）。

## 交互

- 与 evo-fix-distill-retry-ledger-auto-close：假欠账（产物提交已在、行未勾）自动闭环继续有效。
- 与 evo-add-distill-retry-ledger-aging：龄期展示、72h 升 major、升级穿透节流继续有效；suspended 行不参与催办发射。
