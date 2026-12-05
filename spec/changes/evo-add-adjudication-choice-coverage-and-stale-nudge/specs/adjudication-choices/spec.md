# 能力：adjudication-choices —— 升级告警裁决覆盖与超时催办

## 规则

1. env_fix_receipt_unverified 注册为 spec_scoped 选项组（确认已修复→resolve 收口 / 环境仍阻塞→重派验证处置），risk_tier=state-advance。
2. verify_regression_missing 注册为全局选项组（spec_scoped=False，对齐 maintree 全局桶先例 core/dashboard/data/adjudication_choices.py:496-513），三选项：停用车道 / 补最小测试体系 / 框架豁免，risk_tier=state-advance。
3. 新增选项 id 不得与存量跨桶冲突（import 期 _assert_registry_consistency fail-fast）；复用既有选项常量须 action/spec_scoped/destructive/requires_payload/risk_tier 五元语义全等。
4. 告警龄期超 24 小时未 handled：admin 唤起通道（admin_monitor 信号摄取与直发路径）自动附载该告警摘要及其 choices，单次附载设条数上限；超 72 小时该告警 severity 升一档且带已升档标记（不重复升）。
5. _unhandled_escalation_aging 既有自省摘要渲染行为保持不变。

## 验收

- 注册表 registered_signal_types 含两类新信号，choices_for 查询返回对应选项组，import 期一致性校验通过。
- 构造 24h+ 龄期未 handled 告警：admin 唤起 prompt 附载告警与 choices；构造 72h+ 龄期：severity 升档恰一次。
- 既有 15 类信号注册一致性与 admin_auto_exec 档位行为不回归。