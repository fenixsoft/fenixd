# 能力：散件 WIP 升级条目指纹核销收口（stray-wip-claim-reconcile 扩展）

## ADDED Requirements

### Requirement: 升级条目纳入指纹认领核销

周期盘点对 maintree_stray_wip_stale 族 kind=escalation 记录执行与 signal 记录同构的认领探测：从 evidence 回提取指纹文件集，检测文件集是否全部被 main 基线后新提交覆盖。

#### Scenario: 文件集全部入库时核销升级条目

- **WHEN** 升级条目回提取的文件集全部被 main 新提交覆盖且工作区 clean
- **THEN** 条目置 handled=True、handled_by=auto-resolve-claim-escalation，resolve_note 回填认领提交 SHA 与「标的物已消解」注记

#### Scenario: 部分入库或回提取失败保守跳过

- **WHEN** 文件集任一未入库、evidence 回提取失败、或非 git 仓库
- **THEN** 条目保持原状，升级节奏与人工出口零变化

#### Scenario: 已处置条目不覆写

- **WHEN** 升级条目已 handled=True（人工处置或既有处理记录在先）
- **THEN** 不覆写既有 handled 族字段、不重复核销

### Requirement: 存量升级条目回填

旧形态无结构化指纹字段的 escalation 条目按 evidence 回提取参与同一探测，失败保守跳过。

#### Scenario: 存量悬挂条目被回填核销

- **WHEN** 存量 handled=False 的同族升级条目文件集可回提取且已全部入库
- **THEN** 按同一核销语义收口并留 resolve_note 痕

### Requirement: fail-closed 边界不变

孤儿处置组生效核查升级（无文件集可提取）不纳入本探测，保持人工裁决出口。

#### Scenario: 孤儿组升级不受影响

- **WHEN** escalation 条目 evidence 无法回提取出文件集（如孤儿处置组生效核查升级）
- **THEN** 不核销、不注记，维持现行 fail-closed 升级语义