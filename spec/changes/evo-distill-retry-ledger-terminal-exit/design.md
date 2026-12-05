# 设计：蒸馏重试台账终局出口

## 现状坐标（2026-12-05 复核，行号对齐 aging SPEC 合入后的主树）

- 台账行本体：.fenix/todo.md 的 knowledge-distill 重试行；`_stale_distill_retry_lines`（core/knowledge.py:1624-1652）只把未勾选/未移除行计为 stale（:1650-1652）。
- 登记时刻：`_register_todo_retry`（core/knowledge.py:1488-1512）经 `append_todo_line` 写行，**行内不含时间戳**——登记时刻由行归位日期节（`## YYYY-MM-DD`）承载；`append_todo_line` 以整行精确比较做幂等去重（core/knowledge_backfill.py:210-253，尤其 :246；「行内嵌时间戳使去重分支恒死」为既有结论 core/knowledge.py:1493-1497）。
- 消费点：`check_retry_ledger_age`（core/knowledge.py:1893-2046），唯一自动出口是 `_distill_commit_history`（:1698）发现蒸馏产物提交并 `_check_off_todo_line`（:1741）勾选。
- 催办发射与节流：core/knowledge.py:1996-2046；阈值常量 :1588（24h）/:1596（72h）。
- 独立重试队列：.fenix/knowledge-distill-pending.json（batches 数组，`_read_pending_ledger` :2822）。**写盘不等于派发**——现有唯一消费方是 daemon 启动时的 `recover_pending`（fenixd.py:1004-1011 / core/knowledge.py:3868），运行期无 pending 轮询器。运行期重派 MUST 走既有派发入口 `dispatch_distill`/`dispatch_distill_batch`（:4058/:4090），其内部同步 `_ledger_append` 落 pending 并交 worker 串行消费、继承 `_gate_distill` 门控。
- 蒸馏 run 产物：`knowledge-distiller-*.jsonl`，事件行 started/round/heartbeat/result/error（`_distill_run_artifact_open` :2942 起）；**started 与 result 行均不记录 model 字段**。成功证据只能按「同蒸馏车道 + 登记日窗」判读；被拒模型名从失败行 reason 提取（`_extract_rejected_model` :1563），与当前 `knowledge.model` 配置（`_spawn_model_from_config`）比对确定「同模型」。产物在 `.fenix/runs/`（活跃）与 `.fenix/runs/archive/`（归档）两处，扫描须覆盖两者。

## 方案

1. **归因签名注记**：`_register_todo_retry` 从传入的 reason（非零退出路径已内嵌 stderr 尾部，:3800-3845）经 `UNRECOGNIZED_MODEL_TEXT_PATTERNS`/`_extract_rejected_model` 提取归因签名与被拒模型名，在台账行尾追加行内 HTML 注释 `<!-- distill-retry: cause=<签名> model=<模型名|-> -->`，不破坏人工可读。**不写入登记时刻**（沿用日期节口径）：行内嵌 ISO 时刻会让 `append_todo_line` 的整行幂等去重每次 miss，重复失败重复登记（core/knowledge.py:1493-1497 既有结论）；注记只含确定性字段，同一失败形态重复登记仍被去重。无识别签名时写 `cause=unknown`（fail-open，R2 不触发）。注记追加在行尾，`_RETRY_LINE_NAMES_RE`（:1671）与 `_check_off_todo_line` 的精确定位不受影响；注记不参与勾选判定。注记解析（cause/model/adjudicated/suspended）集中为纯辅助函数。
2. **改判复审**：`check_retry_ledger_age` 在既有产物自动闭环之后、催办发射之前逐行复审 stale 行：
   - 跳过带 `adjudicated=<日期>` 注记的行（同一行至多改判一次）与 suspended 行；
   - 归因签名须属 `TRANSIENT_MISATTRIBUTION_CAUSES`（模块级常量，来源：spec/knowledge/domains/knowledge-atlas/knowledge-distill-pipeline.md 与 run-resilience/cli-stderr-noise-filtering.md；本 SPEC 固定为 `{"unrecognized_model"}`），否则不改判（R4）；
   - 被拒模型名须与当前 `knowledge.model` 一致；未配置或提取不到时视为无同模型证据，保守不改判；
   - 同车道成功证据：扫描 `.fenix/runs/` 与 `.fenix/runs/archive/` 的 `knowledge-distiller-*.jsonl`，存在末态 result 的终态行且 `timestamp` 落在该行登记日期节当日 `[零点, 次日零点)`；产物缺失/不可读按无证据 fail-open；
   - 幂等：改判前读 pending 台账，若已有与行内归档名相交的批次则视为已重派，只补注记不重复派发（覆盖「已派发未注记」的崩溃窗口）；
   - 改判动作：先经 `dispatch_distill_batch` 派发（可注入 dispatcher 供测试；内部落 pending 台账；`_gate_distill` 拒绝时返回 dispatched=False），派发成功即用 `_check_off_todo_line` 同款持锁读改写把旧行勾选并追加 `adjudicated=<日期>` 注记；被确定性门控拒绝时只追加注记以停止 300s 循环重试；内部异常不改判、下周期重试。项目日志留痕改判与派发结果。
3. **龄期封顶挂起**：`RETRY_SUSPEND_AFTER = timedelta(days=14)`；stale 行龄期超阈值且 pending 台账无与行内归档名相交的批次时，持锁把 `suspended=<日期>` 注记追加到行尾并记日志。`check_retry_ledger_age` 在 stale 计算后剔除带 suspended 注记的行（不参与改判、催办、fingerprint 与升级判定），从而停止催办发射。移除 suspended 注记即复位：行文本变化使 fingerprint 变化，下一次检查点重新计入催办；人工勾选/移除后自然停发。**改判复审先于挂起判定**（同轮先改判、再挂起），避免本可改判的行先被封顶。

## 风险与对策

- 误改判导致重派风暴：双证据（已知瞬态误判面 + 同车道登记日当日成功终态行 + 模型一致）同时在场才改判；同一行 `adjudicated` 注记使改判至多一次；pending 相交检测防「已派发未注记」窗口重复派发。
- 封顶挂起掩盖真欠账：suspended 只停催办，台账行与知识页缺位事实保留，复位接口明确（移除注记）；阈值 14 天长于 major 升级线（72h），确保升级机制先充分暴露；改判优先于挂起判定。
- 注记与人工勾选互扰：注记用行尾 HTML 注释形态、不参与勾选判定，行名解析正则与精确行定位不受影响；任务 1.2/3.1 覆盖兼容性测试。
- 行内注记破坏去重：注记只含确定性字段（cause/model/日期），不含 ISO 时刻；同一失败形态重复登记仍被整行精确去重。
- 运行期崩溃：派发入口内 pending 台账先落盘（`_ledger_append`），daemon 重启 `recover_pending` 可续跑；注记失败时 pending 批次已在册，下周期经 pending 相交检测不重复派发。
