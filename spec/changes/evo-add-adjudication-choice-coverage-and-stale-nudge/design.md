# 设计：升级告警裁决覆盖与超时催办

## 改动点（单仓：fenixd）

1. core/dashboard/data/adjudication_choices.py：新增两个选项组常量（对齐 _REVISE_SCENARIO_REVERIFY:117 / _ARCHIVE_UNTRACKED_STRAY:231 形态）并汇入 _ADJUDICATION_REGISTRY（:268）；verify_regression_missing 按 spec=null 全局桶登记 spec_scoped=False，env_fix_receipt_unverified 按 spec_scoped=True；新写选项 id 避开存量跨桶 id。
2. core/admin_monitor.py：在信号摄取/直发唤起路径（:5676-5714）挂超时附载——唤起时扫描未 handled 且龄期>24h 的升级/信号类告警，注入告警摘要与 choices_for 结果；72h 升档在告警存储更新处实现且带已升档标记防重复。
3. core/self_review.py：UNHANDLED_ESCALATION_AGING_HOURS 常量与 _unhandled_escalation_aging（:263）作为催办数据源复用（必要时导出），不改变自省摘要行为。

## 机制事实（实测）

- 发射点接线单源在 core/pm_engine/family.py:2528-2538（注册即自动携带 choices 进告警记录与 Dashboard 下拉），本 SPEC 无须改动该文件。
- core/admin_auto_exec.py:459-467 仅自动执行 reversible-experiment 档，state-advance 标注天然不进自动执行。
- 龄期数据源：core/self_review.py:263 _unhandled_escalation_aging 现成。

## 风险

- admin 唤起附载扩大 prompt 体积：限定「升级/信号类+未 handled+超龄」三重过滤并设单次附载上限（5 条）。
- verify_regression_missing 三选与未来根治件的让位：选项 desc 注明过渡 shim 属性，根治件归档后可安全摘除注册（选项摘除不影响已 resolve 记录）。