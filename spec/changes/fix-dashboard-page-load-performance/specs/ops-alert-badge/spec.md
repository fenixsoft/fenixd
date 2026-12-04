# ops-alert-badge Spec

## MODIFIED Requirements

### Requirement: 运维菜单告警徽标计数

侧栏「运维」菜单项 SHALL 在存在待人工裁决告警时显示红点数字徽标。计数口径：未处理（未标记已处理、未失效 superseded）且携带非空裁决 `choices` 的告警条数；知情类告警（无 choices）与已处理/已失效告警 MUST NOT 计入。计数数据源 MUST 为轻量计数端点（`GET /api/alerts/count`，跨项目聚合、含夹具告警过滤，与全量 `GET /api/alerts` 计数口径严格等价），响应体 MUST ≤1KB（仅计数结果）——MUST NOT 为算红点数拉取全量告警响应体（基线 235KB/次，每次页面加载与 SSE 事件重拉）。徽标随菜单项常驻展示，不依赖概览页或运维页处于激活态。

#### Scenario: 待裁决告警计数

- **WHEN** 存在 2 条未处理且携带 choices 的告警与 3 条未处理的知情类告警（无 choices）
- **THEN** 运维菜单项显示红点数字「2」，知情类不计入

#### Scenario: 标记已处理后计数递减

- **WHEN** 用户在运维页对一条待裁决告警标记已处理（或裁决执行成功）
- **THEN** 徽标计数同步递减；计数归零后徽标消失（不显示「0」）

#### Scenario: 已失效告警不计数

- **WHEN** 一条携带 choices 的告警被 superseded 标记失效
- **THEN** 该告警不计入徽标计数

#### Scenario: 计数端点轻量等价

- **WHEN** 同一磁盘状态下分别请求 `/api/alerts/count` 与全量 `/api/alerts`
- **THEN** 计数端点响应体 ≤1KB 且数值等于全量响应按口径（未处理且 choices 非空，含夹具过滤）filter 的结果
