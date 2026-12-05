# 验证报告：evo-stray-escalation-claim-closeout

> ⚠️ 本报告由框架于 2026-12-05T02:23:10Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-05T02:22:57.401608+00:00+run-result@mtime1796437384849302243

## 结论：✅ 通过（verified）

**状态：verified — 4/4 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 4/4 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 4 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 1.69M |
| 本链增量 Token（输出） | 0.04M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| escalation-full-claim-resolve-closes-entry | ADR-393 交付语义重定向：全入库收口正例——存量旧形态 signal（无结构化指纹字段，清单段回提取）与同族升级条目（evidence 含「指纹=」token），人工提交认领全部指纹文件后周期盘点：signal 核销（handled=True、handled_by=auto-resolve-claim），升级条目跟随降级注写（severity→info、close_cause=degraded-by-claim、「标的物已消解」注记含佐证提交 SHA、handled 保持 False 待人工确认） | pass | 0/8 | - |
| escalation-partial-claim-conservative-keep | 部分入库保守不核销（ADR-393 交付语义）：signal 文件集仅部分被基线后提交覆盖（其余仍脏）时，signal 不核销、同族升级条目不降级，两条记录逐字段原样保留，升级节奏与人工队列可见性零变化 | pass | 0/4 | - |
| escalation-extraction-failure-and-orphan-keep | 回提取失败与孤儿升级保守跳过（ADR-393 交付语义）：evidence 无清单段且无结构化字段的 signal 回提取失败保守保留；孤儿处置组生效核查升级（evidence 无「指纹=」token）关联不上命中条目不降级——同 sweep 设命中对照 signal 佐证盘点在跑，fail-closed 人工出口零变化 | pass | 0/6 | - |
| escalation-handled-entry-not-overwritten | 已处置条目不覆写（ADR-393 交付语义）：人工处置在先（handled=True、handled_by=human）的升级条目即便同 token signal 命中核销也不降级覆写（未处置同 token 对照条目被降级佐证判别力），人工处置记录逐字段保留 | pass | 0/6 | - |

## 本轮场景集变更

当前稳定场景集共 4 个（第 1 轮）。

- 首轮写入 4 个场景

