# 设计：升级告警终态自动收口扩容

## 关键决策

- D1 挂 terminal-only 族而非宽松族：复用既有条件 spec_delivered_adjudicated（core/alert_lifecycle.py:61，终态 done/pushed/archived）注册 env_fix_receipt_unverified。安全性依据：done 需过洗白门禁（重验翻绿），done 是强于 expected testing 的落地证据；对照组 spec_terminal_or_unblocked 会把在途 SPEC 告警提前收口（:163-168 instant_fail_storm 反例），不可用。
- D2 两处落点一次改完：_SIGNAL_CONDITIONS（:147-174）加注册项 + BACKFILL_SIGNAL_TYPES（:91-95）加回填项；新告警无需改创建点（admin_monitor.py:8975-8977 创建点已调 attach_trigger，注册即自动携带）。存量条目收口时机：回填是**进程生命周期一次性语义**（admin_monitor.py:5549 `backfill = not _lifecycle_backfilled`、:5600 首轮成功即置位、:2344 构造时初始化 False；docstring :5501「daemon 启动首轮扫描附带存量回填」）——无 trigger 存量条目在 **daemon 下次启动的首轮巡检**收口，不是每轮；带 trigger 的新告警不依赖回填、注册后每轮巡检即可收口（find_resolvable 常规轮 backfill=False 只影响无 trigger 路径，alert_lifecycle.py:472-475）。评审补注 2026-12-05：4d9d041fd54c 等存量例已于 2026-12-02 被人工批量 handled=true，evaluate_alert 的 handled 门（alert_lifecycle.py:433-434）使其不再进入回填，此处仅作机制示例。
- D3 结构化锚点用 spec 字段：对账按告警的 spec 字段对 STATE 状态表（state_machine.read_all）评估；evidence 自由文本里的 expected_status 无结构化形态、不作锚点；archived 非状态机产出值，由 spec_delivered_adjudicated 既有兼容逻辑承担，本例覆盖 done 即命中。
- D4 收敛升级族显式排除：verify_regression_missing 的 spec=None 形态不注册；其出口是人工三选一裁决（升级单 7eb7f1e8c368/9b0cbf8e7ebd/59a0dfb2818f/998ecf99ec7a），自动收口会架空孤儿处置生效核查的 fail-closed 防线。

## 风险与对策

- 风险：误收口仍需人工的告警——对策：仅 terminal-only 族且仅此一类；非终态（在途 testing）不收口（R4）；SPEC done 前提是全量重验翻绿，残余风险为「done 后人为翻案」场景，与既有九类自动收口语义一致、可接受。
- 风险：回填把与 SPEC 无关的历史条目误收口——对策：回填与在册同走 effective_condition 严格分支（:485-487 口径归一），仅 spec 字段可解析且状态表命中终态才收口，其余维持原状。
- 风险：注册表扩容后评估成本上升——对策：条件为纯函数判定，5 分钟巡检量级下成本可忽略（既有九类同机制在跑）。