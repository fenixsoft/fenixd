# 设计：蒸馏重试台账终局出口

## 现状坐标（2026-11-29 复核实测）

- 台账行本体：.fenix/todo.md 的 knowledge-distill 重试行；_stale_distill_retry_lines（core/knowledge.py:1579-1609）只把未勾选/未移除行计为 stale（:1583-1585）。
- 消费点：check_retry_ledger_age（core/knowledge.py:1885-1906），唯一自动出口是 _distill_commit_history（:1653）发现蒸馏产物提交。
- 催办发射与节流：core/knowledge.py:1937-1997；阈值常量 :1543（24h）/:1551（72h）。
- 独立重试队列：.fenix/knowledge-distill-pending.json（batches 数组）；催办去重簿 .fenix/knowledge-distill-retry-state.json。

## 方案

1. 归因签名注记：登记重试行时从失败 run 的 stderr 尾部提取归因签名（沿用既有 unrecognized_model 等形态标识），以行内 HTML 注释形态追加（如 distill-retry: cause=<签名> registered=<ISO 时刻>），不破坏人工可读；_stale_distill_retry_lines 解析兼容新注记。
2. 改判复审：检查点消费时对带签名的 stale 行先比对知识页已知瞬态误判面清单（spec/knowledge/domains 已登记页），再扫描 .fenix/runs/archive/ 中同模型、登记时刻之后的成功终态行；双证据齐备即改判——重入 pending 队列（交由既有消费机制重派并受其节流），todo.md 行内注记改判时刻，项目日志留痕。
3. 龄期封顶挂起：stale 行龄期超 14 天且 pending 队列无该行对应批次时，行内注记转 suspended 并跳过催办发射；移除 suspended 注记即复位重新计入。阈值与清单放模块级常量，便于测试与后续配置化。

## 风险与对策

- 误改判导致重派风暴：R2 要求双证据（已知瞬态面 + 同模型后续成功样本）同时在场，缺一不改判；改判走既有 pending 队列消费机制、继承其节流。
- 封顶挂起掩盖真欠账：suspended 只是停催办，台账行与知识页缺位事实保留，复位接口明确；阈值 14 天长于 major 升级线（72h），确保升级机制先充分暴露。
- 注记与人工勾选互扰：注记用 HTML 注释形态、不参与勾选判定，任务 1.2 覆盖兼容性测试。
