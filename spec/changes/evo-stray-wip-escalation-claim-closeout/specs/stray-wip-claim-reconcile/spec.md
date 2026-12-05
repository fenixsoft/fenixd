# 能力规格：stray-wip-claim-reconcile（ADDED）

## 概述

散件 WIP 认领复查（claim-reconcile）的收口面扩围：指纹文件集被人工提交收编后，同族未处理 escalation 升级条目同步降级注记为已解待确认，不再跨日悬挂占信号面。

## ADDED Requirements

### Requirement: escalation 条目认领同步降级

- WHEN 认领复查（claim-reconcile）判定某信号指纹文件集已全部被基线后提交覆盖且工作区 clean
- SHALL 将同 signal_type 且 handled=False 的 escalation 条目 severity 降为 info，附「标的物已消解」注记与佐证 commit hash（close_cause 署名先例），handled 保持 False 待人工确认；判定跟随其关联 signal 条目（文件集与 created 基线均复用 signal 条目，escalation 不按自身基线独立重判）

### Requirement: disposition 留痕排除保持

- WHEN 认领复查产生任何写回
- SHALL 继续排除 disposition 留痕条目（既有文档化刻意设计不变，写回白名单只扩 escalation 一族）