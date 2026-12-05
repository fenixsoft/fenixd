# 能力规格：api-stall-observability（ADDED）

## 概述

单 run 维度的 API 停滞越线告警：累计停滞时长或停滞占墙钟比例越线的 run 在收尾盘点时向 admin 信号面落 warning 级信号；60~120 秒停滞轮计入 info 计数，消除大上下文 run 的静默白等盲区。

## ADDED Requirements

### Requirement: 单 run 停滞累计越线告警

- WHEN 某终态 run 的累计停滞时长 >300 秒，或停滞时长占该 run 墙钟 >50%
- SHALL 在 admin 信号面落一条 warning 级停滞信号，携带 run id、stall_total、墙钟占比；success 终态不豁免本档

### Requirement: 60~120 秒停滞轮计数

- WHEN 某轮 API 往返停滞时长落在 60~120 秒区间（低于现行分级入口 120 秒阈值）
- SHALL 计入该 run 的 info 停滞计数并在汇总行透传，不产生逐轮事件行