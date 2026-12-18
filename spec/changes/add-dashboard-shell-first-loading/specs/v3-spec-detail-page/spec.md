# v3-spec-detail-page Spec（Delta）

## MODIFIED Requirements

### Requirement: 详情页入口与路由

v3 新增路由 `/projects/:name/:spec`；SPEC 列表页中每行的 spec 名称可点击，跳转至该 spec 的详情页；详情页提供返回列表的导航（返回至 `/projects/:name`）。详情页 MUST 遵循 dashboard-shell-first-loading 加载模型：页面框架（统一标题栏、返回入口、卡槽外框、页签条）首帧渲染，数据未到时数据区为静态骨架，MUST NOT 以整页 `Spin` 替换页面主体；「不出现占位内容」指不出现建设占位页（PagePlaceholder 类），骨架占位不在此列。数据落地后头部展示 spec 名称、状态与元信息。

#### Scenario: 从列表进入详情

- **WHEN** 用户在 SPEC 列表点击某行 spec 名称
- **THEN** 跳转至 `/projects/<project>/<spec>` 详情页，首帧可见标题栏（spec 名称、返回入口）与卡槽骨架；数据落地后头部展示 spec 名称、状态与元信息，不出现建设占位页

#### Scenario: 返回列表

- **WHEN** 用户点击详情页的返回导航
- **THEN** 回到该项目 SPEC 列表页，列表数据保持可用

## ADDED Requirements

### Requirement: 详情页首载占位与请求时序

详情页 `detail` 为 null 时 MUST 渲染：标题栏（name / spec 取自路由）、顶部卡栈每卡槽的静态骨架、页签条（计数徽标缺省不显示）、当前页签体骨架；依赖数据的操作控件 MUST NOT 可用（位于骨架槽内不渲染）；`ModeTag` 等依赖 detail 的标签随槽隐藏。占位 MUST 以卡片槽级条件渲染实现，子组件契约保持接收非空 `detail`。SPEC 快速切换（同实例不重挂载）时 MUST 将 `detail` / `error` 复位为 null 使骨架重现，MUST NOT 沿用上一 SPEC 的内容。首载失败（`error && detail === null`）在数据区原位渲染错误提示。

#### Scenario: 数据未到时槽级骨架

- **WHEN** `GET /api/specs/<spec>?project=` 被挂起，用户进入详情页
- **THEN** 标题栏与页签条可见，顶部卡栈与当前页签体为静态骨架，页面无整页 Spin，无可用状态变更 / 清除告警 / 发起集成验证按钮

#### Scenario: 切换 SPEC 复位骨架

- **WHEN** 用户经快速切换从 SPEC A 切到 SPEC B（同实例）
- **THEN** A 的内容立即移除、骨架重现，B 数据落地后原位填充；A 的迟到响应被既有守卫丢弃

#### Scenario: 首载失败原位报错

- **WHEN** 首次 `getSpecDetail` 失败且 `detail` 仍为 null
- **THEN** 标题栏与页签条保留，数据区渲染错误提示

### Requirement: 详情页请求时序

详情页挂载期 MUST NOT 发起 `GET /api/specs?project=`（下拉数据按 spec-detail-quick-switch 按需拉取）；`GET /api/alerts` MUST 在 `detail` 首次非空（经 REST 或 SSE 任一通道写入）之后才发起；正常 REST 先到时序下 MUST NOT 与 `getSpecDetail` 同窗并发——SSE `detail` 先落地的交错以 `detail` 写入时刻为准发射（此时在飞的 `getSpecDetail` 响应将被既有 `appliedSeq` 守卫丢弃，不视为违反本条）；其余轻量伴随请求（playgroup/summary、config、spec-doc）可维持挂载期并发。MUST NOT 改用 `/api/alerts?project=` 分支。

#### Scenario: 挂载期无全量摘要请求

- **WHEN** 用户进入详情页（列表行点击或域外直达两条路径）且不展开下拉
- **THEN** 网络面板不出现 `GET /api/specs?project=`

#### Scenario: 告警请求晚于主体详情

- **WHEN** 用户进入详情页，录制网络请求时序
- **THEN** `GET /api/alerts` 的发起时刻晚于主体详情数据落地时刻（`detail` 首次非空——正常 REST 先到时序下即 `getSpecDetail` 响应完成之后；SSE 先到交错以 `detail` 写入时刻为准），且 URL 不带 `project=` 参数

#### Scenario: SSE 先到同样触发告警拉取

- **WHEN** 进入详情页后 SSE `detail` 事件先于 REST 响应落地
- **THEN** 骨架被 SSE 数据填充，`GET /api/alerts` 随之发起；REST 响应到达后被既有 `appliedSeq` 守卫丢弃并触发补偿重拉，页面不回退旧态
