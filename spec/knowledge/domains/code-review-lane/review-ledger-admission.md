# 审查台账准入门（review-ledger-admission）

<!-- knowledge: capability=review-ledger-admission rev=2
     sources=spec/changes/narrow-review-fix-loop -->

审查发现进入台账 `items.jsonl` 前的准入判别：台账只装有限缺陷集（major+，或 correctness/security 的 minor），其余（info、其他类别的 minor、未知档位）在 upsert 入口直接丢弃只计数。审查提示词按同一规则收窄上报口径（见 [code-review-agent](code-review-agent.md)），入账门是硬保证，提示词收窄省掉注定被丢弃的产出，并使丢弃计数成为审查器口径漂移的信号。

## 规则

- 准入谓词 `finding_admitted(finding, policy)` 为纯函数（不读台账、不写台账），供 `upsert_findings` 与测试直调。`policy` 缺省 `defect`；`all` 档恒准入（逐字节旧行为，作回滚通道与灰度对照）；非 dict 输入两档均按不准入处理。
- `defect` 档准入条件（满足任一即入）：
  - `category` 以 `regression-` 为前缀（回归来源豁免，保持既有当日重修语义，与 severity 门限的豁免口径同源）；
  - 归一化后 `severity` ∈ {critical, major}（漂移值域 high/medium→major、low→minor 经 `normalize_severity` 归一参与判别）；
  - 归一化后 `severity` = minor 且 `category` 归一化（去首尾空白、小写）∈ `("correctness", "security")`（`_ADMITTED_MINOR_CATEGORIES` 单点扩表位，不做类别白名单可配）。
- 配置键 `admin.code_review.ledger_admission`，常量 `LEDGER_ADMISSION_VALUES = ("defect", "all")`、缺省 `LEDGER_ADMISSION_DEFAULT = "defect"`；读取器 `get_code_review_config` 词表外/非字符串回退 `defect` 并沿 `_warn_reader_once` 告警通道留痕，不阻断评审与修复主链。模块级解析入口 `ledger_admission_config(project_root)` 沿 `severity_gate_config` 同款 fail-open 范式（配置层任何异常回退缺省）。`.fenix/config.template.yaml` 以注释形态列出该键与缺省值；Dashboard 设置页「质量」页签代码质量卡提供两项下拉控件，`config_admin` 缺省/合并/校验三处登记（词表外值 400 拒绝）。
- 入口丢弃与计数：`upsert_findings` 在计算指纹之前对每条发现判别，不准入即跳过（不插入、不更新、不参与相似合并、不写 `alias_titles`），计入返回值新增键 `skipped_admission`；既有 `inserted` / `updated` 键语义不变。有丢弃时 warn 一条（含 run_id、生效档位、条数），零丢弃不留痕；`all` 档恒 0。准入过滤对所有 `review_kind`（scheduled / manual_full / manual_window / impl-ocr / regression-fix）一致生效。
- 入账统计落盘：每轮审查落账后（含抢救落账路径 `_salvage_upsert_and_writeoff_anchor`）把 `{run_id, at, policy, inserted, updated, merged_similar, skipped_admission}` 经 `write_ingest_stats` 原子覆盖写 `.fenix/code-review/ingest-stats.json`（flock + 临时文件 rename）；写失败只 WARNING 不改变落账结果。
- 读侧透出：`read_progress` 增 `ingest_stats` 字段（`read_ingest_stats` 原样透出；文件缺失/损坏/非 dict 为 `null`，不抛）；Dashboard 进度接口与项目页「代码审查」分面「上轮入账」一行消费（入 N / 相似合并 M / 准入丢弃 K（档位 P））。
- run_metrics 留痕：`run_code_review` 收尾在有丢弃时经 `_log_lane_run_metrics` 可选 `admission` 参数转发 `runner._log_run_metrics`，行携带 `admission_skipped` 键；不传时行不带该字段（与 toolface 双端参数先例同款向后兼容）。
- 与 severity 门限（`severity_batch_gate_enabled`，现关）正交：准入门管「什么进台账」，门限管「进台账的什么当天修」，两键不联动。存量 open 条目零迁移：部署后台账里的 open 条目（任意严重度）照常走既有修复，准入从下一次审查生效。
- 两处规则同源表述：准入谓词与本页规则、`agents/code-review.md`「发现准入」段三处口径一致（提示词收窄与 tasks 成对交付，D3）；丢弃计数接近 0 才是正常态，回升即审查器口径漂移。

## 代码锚点

- 准入谓词与档位解析：core/code_review.py（`finding_admitted`、`ledger_admission_config`、`LEDGER_ADMISSION_VALUES` / `_ADMITTED_MINOR_CATEGORIES` / `LEDGER_ADMISSION_DEFAULT`）
- 入口过滤与计数：core/code_review.py:upsert_findings（指纹计算前判别、`skipped_admission` 计数与 warn）
- 入账统计：core/code_review.py（`write_ingest_stats` / `read_ingest_stats` / `ingest_stats_path`）与 core/agent_runner/maintenance_runs.py（主路径与 `_salvage_upsert_and_writeoff_anchor` 落账段）
- 读侧透出：core/code_review.py:read_progress（`ingest_stats` 字段）与 core/dashboard/data/code_review.py（转导原样透出）
- 配置读取器：core/config.py:get_code_review_config（`ledger_admission` 键）；写侧校验 core/dashboard/data/config_admin.py（词表外 400、`_SYNC_DICT_SUBKEY_APPLY` 谓词表）
- run_metrics：core/agent_runner/maintenance_runs.py:_log_lane_run_metrics 与 core/agent_runner/runner.py:_log_run_metrics（可选 `admission` 参数、`admission_skipped` 条件落键）
- 提示词口径：agents/code-review.md「发现准入」段
- 守卫测试：tests/test_review_ledger_admission.py

## 溯源

- 2026-12-18 narrow-review-fix-loop（spec/changes/narrow-review-fix-loop） — 新建本页：准入谓词与两档配置（defect 缺省 | all 回滚；config.template.yaml 注释登记与设置页质量卡下拉）、入口丢弃与计数（skipped_admission，指纹计算前判别）、ingest-stats.json 覆盖写与 read_progress.ingest_stats 透出、run_metrics admission_skipped 条件落键、与 severity 门限的正交分工；审查提示词「发现准入」段同步收窄（D3 两处同源）。
