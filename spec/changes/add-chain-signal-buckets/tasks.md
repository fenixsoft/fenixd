# Tasks — 登记链终点信号裁决桶并补读侧回退

## Deliverables

```yaml
- path: core/dashboard/data/adjudication_choices.py
  kind: modify
- path: core/dashboard/data/admin_alerts.py
  kind: modify
- path: tests/test_adjudication_choices.py
  kind: modify
- path: tests/test_chain_signal_buckets.py
  kind: new
- path: spec/knowledge/domains/admin-ops/ops-alert-badge.md
  kind: modify
- path: spec/knowledge/domains/admin-ops/chain-observability.md
  kind: modify
- path: spec/changes/add-chain-signal-buckets
  kind: reference
```

## 1. 登记两个链终点信号裁决桶（spec：adjudication-choices-registry「verify_repeat_failure 裁决桶」「scenario_defect_reroute_exhausted 裁决桶」；design D1）

- [x] 1.1 core/dashboard/data/adjudication_choices.py：新增 verify_repeat_failure 桶（ignore 复用 token_budget 同款五元组形态 spec_scoped=False/reversible-experiment；manual_fixed_reverify、force_advance 按引用复用既有单源常量；_ABANDON 引用收尾），desc 文案对齐 core/pm_engine/verification/escalation.py:1404 发射语义（主出口=人工链外合回后重置验证重跑，红线 3 禁 Agent 代行 merge 故不新增 merge 动词）；新增 scenario_defect_reroute_exhausted 桶（revise_scenario_reverify 按引用复用 _REVISE_SCENARIO_REVERIFY 保留 requires_payload=True 载荷门、continue_auto_fix、manual_fixed_reverify 复用既有常量、_ABANDON 收尾），desc 对齐 :2103/:3325 两发射点 recommended_action 出口①②③④；桶区位置随既有升级面分组，全部选项跨桶五元组（action/spec_scoped/destructive/requires_payload/risk_tier）一致以通过加载期一致性自检
- [x] 1.2 tests/test_adjudication_choices.py：:131 桶基线 15→17（_EXPECTED_CHOICE_IDS 同步增 verify_repeat_failure 与 scenario_defect_reroute_exhausted；测试函数名 test_covers_exactly_15_signal_types 同步更名为 17 形态，防断言已改而函数名残留 15 误导），补两桶断言——choices_for 四选项 id 集精确、链上 Admin 白名单面（ADMIN_CHAIN_EXCLUDED_CHOICE_IDS 过滤）verify_repeat_failure 仅剩 ignore/manual_fixed_reverify、scenario 桶仅剩 revise_scenario_reverify/continue_auto_fix/manual_fixed_reverify，import 后外层与选项均为 MappingProxyType

## 2. 读侧注册表回退（spec：adjudication-choices-registry「渲染读侧注册表回退（双通道补全）」；design D3/D4/D5）

- [x] 2.1 core/dashboard/data/admin_alerts.py：新增模块内单点注入助手（记录 choices 键缺失或 None 且 choices_for(signal_type) 非空时对 dict(rec) 防御拷贝注入注册表选项副本；isinstance(ch, list) 判别式对齐 alert_routes.py:676 禁 or 判空——显式 [] 与已有列表值一律不动=快照优先；signal_type 缺失按未注册天然跳过），alerts_overview 在未处理视图派生前应用（已解决视图不注入）、chain_overview 在 escalations 派生后 queue 推导前应用（auto_exec 投影与 esc_stats/problem 归桶口径不受影响）；helper 注释标注「视图级、不落盘」依据 admin_store.py read_all 每次重新解析返回独立对象（:1191-1197 docstring）
- [x] 2.2 tests/test_chain_signal_buckets.py（新建）：覆盖 spec 全部 Scenario——①无 choices 存量记录经 alerts_overview 未处理视图带注册表选项且 /api/alerts 聚合其余形状（projects/total_unhandled/resolved）不变形；②无 choices 存量链终点件经 chain_overview 进 queue 且 choices 非空；③显式 [] 两视图均不注入且 alert-resolve 保持「无合法 choice 集」400；④快照与注册表不一致时以快照为准不覆盖；⑤注入不落盘（调用前后 admin_alerts.json 原文逐字节一致）；⑥alert-resolve 对无 choices 存量 verify_repeat_failure 记录提交 manual_fixed_reverify 不再 400（临时项目/monkeypatch 隔离，不触真实主树）

## 3. auto-exec 隔离边界回归（design D2）

- [x] 3.1 tests/test_chain_signal_buckets.py：补最坏用例——无 choices 快照的存量 verify_repeat_failure / scenario_defect_reroute_exhausted 记录带 arbiter_upgrade.recommended_action 正向提及 reversible 选项文本，断言 core/admin_auto_exec.py 策略扫描（scan_once 或其候选解析入口）不产生自动执行计划（判据①候选集取记录 choices[] 快照为空，宁跳过勿误执行；引擎读路径 AdminStore.read_all 直连不经视图，读侧注入永不到达引擎）

## 4. 知识页口径分离语义（proposal R4；design D6）

- [x] 4.1 spec/knowledge/domains/admin-ops/ops-alert-badge.md：增补「badge 与页面待办口径分离」段——badge=全裁决面计数（choices 非空未处理，含告警记录页签件）、链人工队列=链上升件子集（choices 非空未收口）、告警记录页签=全量未处理，三面数字可不同且各有含义，给「何时数字不同属正常」判定并记本次两桶登记实例（badge 2→4、队列 0→2 属修复本体非回归）
- [x] 4.2 spec/knowledge/domains/admin-ops/chain-observability.md：人工队列口径段回链 ops-alert-badge 口径分离段；两页增补均不改 spec/knowledge/index.md（无新页面）

## 5. 全量回归与端到端确认

- [x] 5.1 运行测试面 tests/test_adjudication_choices.py、tests/test_adjudication_choices_risk_tier.py、tests/test_chain_signal_buckets.py、tests/test_dashboard_chain_view.py、tests/test_alert_lifecycle.py、tests/test_escalation_chain.py 全绿（无既有断言因基线 15→17 或注入语义漂移）
- [x] 5.2 重启本机 dashboard 实例（bin/fenix_dashboard.py --serve 沿用原启动方式）后 curl 断言：GET /api/chain queue 含存量件 104d1200115c 且 choices 非空、GET /api/alerts 对应告警条目带注册表选项——兑现 request.md 验收意图（存量滞留件在处置链人工队列与告警记录页签即时浮现且可裁决，无需重发告警）。dsh-plugins 件 e3d217294903 不在本项目存储（实查不在 .fenix/admin_alerts.json），其队列浮现由 2.2 单测②合成件覆盖，本项目实弹件 104d1200115c 以本断言兑现
