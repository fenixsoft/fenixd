# dashboard-read-path-performance Spec

## ADDED Requirements

### Requirement: /api/specs 温读延迟预算与响应级复用

`GET /api/specs?project=X` 在同一磁盘状态（失效签名未变、索引已热）下重复请求时，服务端 MUST 复用上一轮响应产物（已构建摘要列表/已序列化响应字节），MUST NOT 每请求重付摘要重算、质量门禁合成、响应体序列化成本。实测基线（2026-12-04，Fenix Harness 622 spec / 657KB 响应体）：温读端到端恒 441–567ms，SummaryIndex 签名缓存的「免重扫」收益未兑现为端到端延迟。预算：温读端到端延迟 ≤200ms。签名翻变时回退全量重建路径（正确性优先于缓存，不牺牲既有同趟原子语义）；既有「SummaryIndex 按项目分槽锁」「get 取数同趟产出失效签名聚合」两个 requirement 语义不变（复用读取仍在项目槽锁内，跨项目不互斥）。

#### Scenario: 温读延迟达标

- **WHEN** 同一磁盘状态下连续两次 `curl /api/specs?project=fenix-harness`（索引已热、签名未变）
- **THEN** 第二次请求端到端延迟 ≤200ms（基线 441–567ms）

#### Scenario: 签名未变不重算

- **WHEN** 签名未变状态下的温读请求到达
- **THEN** 服务端不重跑 per-spec 摘要构建与质量门禁合成（响应产物复用，可经计数器/日志锚定）

#### Scenario: 数据变化后全量重建

- **WHEN** 项目 X 的 STATE.md 被 daemon 写入（签名翻变）后下一次 `/api/specs?project=X` 到达
- **THEN** 返回包含变更后的最新数据（缓存回退全量重建，无陈旧响应）

#### Scenario: 温读响应 ETag 语义保持

- **WHEN** 温读（复用）路径返回 200 响应
- **THEN** 响应附当前 ETag 且与 `invalidation_signature()` 独立签名逐字节等值（同趟原子纪律不变）
