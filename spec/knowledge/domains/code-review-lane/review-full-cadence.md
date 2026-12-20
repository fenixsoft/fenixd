# 周期审查全仓兜底周期

<!-- knowledge: capability=review-full-cadence rev=1
     sources=spec/changes/add-review-full-cadence -->

`admin.code_review.scope=window` 后周期审查只增不核销、只做首轮提取，全仓兜底原只能靠人工 `manual_full`。本能力把全仓兜底周期化：配置键 `full_every_days`（缺省 7 天）+ 水位 `last_full_run_at`，到期自动改跑全仓档（沿用核销/降格/接管全链），水位只在覆盖完整收尾时推进。到期判定落在共享收集函数内，每日检查点、锚续审扫描与早退即时接管三条路径同口径。

## 规则

- **配置键与回退**：`admin.code_review.full_every_days`（`ConfigLoader.get_code_review_config` 随段返回）：正整数天数原样、显式 `0` = 关闭兜底（只信 manual_full）、缺省 `7`；int 或数字串（`"7"`）按整数接受，bool/负数/非数值/非数字串/非整值浮点回缺省并沿 `_warn_reader_once` 告警留痕（显式 null 属缺省语义不告警），不阻断评审主链。仅 `scope=window` 生效；`scope=full` 本就全仓，键无意义。
- **到期判定**（纯函数 `full_cadence_due(state, every_days, now=None) -> (due, days)`）：`every_days <= 0` 恒不到期；`last_full_run_at` 缺失/空/解析失败视为到期（返回 `(True, None)`）；其余按**本地日历日差**（非 168 小时，design D3：`run_at=00:00` 时「7 天后」落在同一时点，避免小时级漂移让周期在 6/7 天之间抖动）判 `days >= every_days`，时钟回拨负差值如实返回并判不到期。
- **到期改跑全仓档**：`_collect_code_review_checkpoint_manifest` 在 `scope=window` 且 `full_every_days` 非 0 时判定；到期则**仅本次**按全仓收集（等价临时 `scope=full`，不改配置），返回 `review_scope="full"` + `window_start=None`，下游 `review_kind=scheduled` + `window_start=None` 自然获得快照核销资格、覆盖缺口降格与早退即时接管——零新分支（design D1）。日志标注 `full_cadence_due=true, days_since_full=<n>`（水位缺失的首夜态记 `days_since_full=none`）。未到期 window 档行为逐字节不变。判定异常按未到期处理并告警留痕（巡检不因水位脏值中断）。同日防重闸、`run_at` 时点门、夜间静默窗与单飞闸照常生效（判定只改收集面，不碰调度守卫）。
- **三路径同口径**：判定在共享收集函数单源，每日检查点、锚续审扫描、早退即时接管（`_consume_writeoff_anchor` standalone 形态）继承同一到期口径——到期时接管清单按全仓收集剃余，宁多勿漏。
- **覆盖完整水位**：`.fenix/code_review_state.json` 增 `last_full_run_at`（ISO 时刻）。写点唯一：`run_code_review` 收尾段**快照核销解锁的同一判定点**（覆盖完整性守卫解锁、全仓核销分支走完处）调 `save_code_review_state(..., last_full_at=收尾时刻)`。该单源天然覆盖全部全仓档形态——`manual_full` 主 run、scheduled 全仓档主 run（`window_start=None`）、锚续审链与 429/stall/零产物重派链的链式累计完整收尾（链守卫解锁即写）。覆盖不完整（锁定/partial）、error 收场、window 档 run（`window_start` 非 None 只增不核销）不经过解锁分支，自然不写——下一周期继续判到期重试（受既有 `MAX_RESUME` 升级告警兜底）。MUST NOT 在消费侧（admin_monitor / manual worker）重复判定；`resume_of` 是「本 run 续审自谁」的回链（锚续审链尾恒非空），MUST NOT 用作链尾识别或写水位条件。
- **写法与不复位**：`save_code_review_state` 改 read-modify-write 合并——本次未提供的水位键保留既有值（防重写入不抹掉全仓水位、写水位不复位既有 `last_run_date`/`last_run_at`），同文件同原子写口径；`date_str` 与 `last_full_at` 至少传其一。
- **首夜一次性全仓**（design D4）：部署后第一次周期审查即全仓（水位缺失视为到期），顺带做一次快照核销清掉积压 open，之后进入 N 天节奏。`manual_full` 成功同样写水位——人工兜底等价于把兜底周期重新起算。

## 代码锚点

- 配置读取：`core/config.py`（`get_code_review_config` `full_every_days` 守卫，数字串预归一 + `_normalize_int_value` positive=False）
- 水位读写与到期判定：`core/code_review.py`（`save_code_review_state` 合并写、`read_code_review_state` 原样透出、`full_cadence_due`）
- 检查点分流：`core/admin_monitor.py`（`_collect_code_review_checkpoint_manifest` 到期分流，三路径共享）
- 收尾写水位：`core/agent_runner/maintenance_runs.py`（`run_code_review` `if not writeoff_locked` 分支）
- 设置页：`core/dashboard/data/config_admin.py`（`_SYNC_DICT_SUBKEY_APPLY` 谓词 / `write_config` 前置校验 / 缺省回显经读取器）、`core/dashboard/static/src/pages/settings/components/QualityPanel.tsx`（`code_review_full_every_days` 数字框，scope=full 禁用）
- 守卫测试：`tests/test_review_full_cadence.py`

## 溯源

- 2026-12-20 add-review-full-cadence（spec/changes/add-review-full-cadence/） — 新建本能力：`full_every_days` 配置键与回退、`full_cadence_due` 本地日历日差到期判定、检查点共享收集函数到期分流（首夜一次性全仓）、收尾核销解锁判定点单源写 `last_full_run_at`、设置页数字框与 config_admin 三处登记
