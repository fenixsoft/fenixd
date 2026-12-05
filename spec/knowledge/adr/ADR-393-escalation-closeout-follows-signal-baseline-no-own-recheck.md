# ADR-393：升级告警认领收口判定跟随源 signal 基线，不按自身基线独立重判

date: 2026-12-05
status: accepted

## Context

maintree_stray_wip_stale 族中，signal 条目（SIGNAL）与 escalation 条目（ESCALATION）是同一散件问题的先后两态：signal 挂起超过宽限期后才升级发射出 escalation 条目，两者的 created 基线相差可达数小时。人工以提交认领主树直改后，认领复查（claim-reconcile）按 signal 条目的指纹文件集与 created 基线判定「全部入库 ∧ 集合 clean」并核销 signal 条目；但升级条目在写回白名单中结构性缺位——核销只认 kind=SIGNAL、处置 run 收口只认 run 终态、链上收口只认链签名、alert_lifecycle 自愈表不含本族——升级条目永无自动收口出口，同型跨日悬挂已两轮兑现并空转消耗 admin run 处置预算。

为升级条目补自动出口时存在判定基线归属的两难：若让 escalation 条目按自身 created 基线独立重判指纹覆盖，会因「升级发射晚于认领提交（signal 挂起期间用户先提交、宽限期后才升级出条）→ 覆盖提交早于 escalation 自身基线」而永不命中——悬挂缝隙不是被收口，而是被结构性封死成永不可解。

## Decision

升级条目消解不独立判定，跟随其源 signal 条目的判定事实：指纹文件集与 created 基线恒复用源 signal 条目，认领复查判命中后，同 signal_type 且未处理的 escalation 条目经 evidence「指纹=」段 token（发射时逐字拷贝源 signal evidence）关联到本轮已判命中的 signal 条目，跟随降级注写（severity→info、close_cause 专项署名、「标的物已消解」注记含佐证提交 SHA），handled 保持 False 待人工确认收口。衍生条目从不按自身基线重判覆盖。关联不上的条目逐位保留原状走既有升级路径；disposition 留痕排除、既有兜底链（处置 run 收口/链上收口/自愈表）与告警数据模型均不动。

## Consequences

升级发射晚于消解证据的时序缝隙被结构性封死：无论升级条目何时出条，只要源问题被认领收编，同族升级条目必然被降级注写、退出人工待处理队列，不再跨日悬挂空转处置预算。代价有三：其一，降级不是收口终态——升级条目可能承载需人工知晓的 critical 历史，框架不代决，人工确认前条目保持 handled=False 并继续占 unhandled_for 去重位，同族后续升级发射受压制（「已解待确认」的自然延伸）；其二，关联依赖 evidence token 逐字拷贝同源，token 缺失或对应 signal 未命中本轮判定的条目保留原状，仍走人工；其三，后续任何新增的衍生告警自动消解路径都必须沿用「判定跟随源头条目基线」的语义，为衍生条目单独按自身基线建判定属实现禁手。
