# 能力：alert-lifecycle（升级告警终态收口覆盖）

## 需求

### R1 类型注册
- env_fix_receipt_unverified MUST 注册进告警终态对账条件注册表，挂 terminal-only 族条件（终态集 done/pushed/archived）；注册后新告警经创建点既有 attach_trigger 自动携带对账锚点。

### R2 存量回填
- 该类型 MUST 同时扩进存量回填类型表：无 trigger 的历史告警按注册表同条件评估，诉求 SPEC 已终态的自动收口并留痕（handled_by=auto-resolve、resolve_note 含终态与时刻）。

### R3 收敛升级族豁免
- spec 为 None 的孤儿处置收敛核查升级 MUST NOT 注册自动收口条件，保持人工裁决出口。

### R4 非终态不收口
- 诉求 SPEC 处于在途态（drafted/ready/testing 等）时 MUST NOT 自动收口；既有九类注册条目评估行为 MUST NOT 改变。