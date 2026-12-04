# dashboard-conditional-get Spec

## ADDED Requirements

### Requirement: 协商路径签名成本预算

GET 读端点 304 协商判定所需的签名计算 MUST 复用既有内存聚合（SummaryIndex 内存签名、进程探针 TTL memo 等已驻留产物），未变数据源不得在协商路径重付目录遍历 / stat 风暴。实测基线（2026-12-04）：`/api/overview` 304 协商端到端 267ms（有效 If-None-Match 命中仍要重付签名聚合），全量温读 66ms。预算：`/api/overview` 304 协商路径端到端 ≤100ms。「宁缺 304 不假 304」纪律不变——签名复用 MUST NOT 引入假 304：内存聚合的翻变检测语义保持，数据源实际变化时协商 MUST 返回 200 全量体。

#### Scenario: 304 延迟达标

- **WHEN** 携带有效 `If-None-Match` 请求 `/api/overview` 且数据源未变
- **THEN** 返回 304，端到端延迟 ≤100ms（基线 267ms）

#### Scenario: 复用不假 304

- **WHEN** 项目 runs 目录新增 run 记录后，携带旧 ETag 请求 `/api/overview`
- **THEN** 内存聚合翻变被检测，返回 200 全量体（非陈旧 304）

#### Scenario: 304 响应体为空

- **WHEN** 协商命中 304
- **THEN** 响应体为空，传输量 ≤1KB（序列化成本不因复用引入）
