## Deliverables

```yaml
- path: core/knowledge.py
  kind: modify
- path: tests/test_distill_retry_ledger_terminal_exit.py
  kind: new
```

## 1. 台账行归因签名注记

- [x] 1.1 core/knowledge.py：`_register_todo_retry` 从失败 reason（非零退出路径已内嵌 stderr 尾部）经 `UNRECOGNIZED_MODEL_TEXT_PATTERNS`/`_extract_rejected_model` 提取归因签名与被拒模型名，在台账行尾追加 `<!-- distill-retry: cause=<签名> model=<模型名|-> -->` 注记；无识别签名记 `cause=unknown`；注记 MUST NOT 含 ISO 登记时刻（登记时刻沿用日期节口径，保持 `append_todo_line` 整行幂等去重），不破坏人工可读与勾选语义。
- [x] 1.2 core/knowledge.py：注记解析（cause/model/adjudicated/suspended）集中为纯辅助函数；`_stale_distill_retry_lines`、`_RETRY_LINE_NAMES_RE`、`_check_off_todo_line` 兼容行尾注记——注记不参与勾选/移除判定，行名解析与精确行定位不变。

## 2. 终局出口两通道

- [x] 2.1 core/knowledge.py：`check_retry_ledger_age` 在既有产物自动闭环后、催办发射前实现判决复审改判——模块常量 `TRANSIENT_MISATTRIBUTION_CAUSES`（来源知识页登记，固定 `{"unrecognized_model"}`）；被拒模型名与当前 `knowledge.model` 一致；扫描 `.fenix/runs/` 与 `.fenix/runs/archive/` 的 `knowledge-distiller-*.jsonl`，取登记日窗内 result 终态行作同车道成功证据；双证据齐备时经既有派发入口 `dispatch_distill_batch` 重派（可注入 dispatcher 供测试），派发成功勾选旧行并注记 `adjudicated=<日期>`；pending 已有相交批次时只补注记不重复派发；被确定性门控拒绝时注记并记日志；异常 fail-open 不改判。改判与派发结果全程项目日志留痕。
- [x] 2.2 core/knowledge.py：实现龄期封顶挂起——`RETRY_SUSPEND_AFTER = timedelta(days=14)`；无相交 pending 批次的 stale 行超龄后持锁追加 `suspended=<日期>` 注记并记日志；suspended 行从 stale 集合剔除（不改判、不催办、不参与 fingerprint/升级判定）；移除注记即复位重新计入催办。改判复审先于挂起判定。

## 3. 测试

- [x] 3.1 tests/test_distill_retry_ledger_terminal_exit.py：覆盖——改判双证据命中 / 缺一不命中 / 模型不一致保守不改判 / R4 非瞬态反例；同一行跨检查点不重复派发（adjudicated 幂等）与 pending 相交防重；改判后旧行勾选与注记、派发失败重登新行；封顶挂起与复位（suspended 行不催办、不参与升级）；注记行与 `append_todo_line` 整行去重兼容（同一失败形态重复登记不新增行）、行名解析与勾选语义不变；run 产物 / pending 台账 / todo.md 缺失损坏 fail-open。
