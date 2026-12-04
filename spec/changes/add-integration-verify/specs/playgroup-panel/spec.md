# playgroup-panel — delta：overview 常驻面板整体移除

playgroup 工位的观察职责收敛至集成验证车道与时间轴弹窗（见 `integration-verify` / `integration-verify-timeline`），overview 页不再承载工位常驻面板。

## REMOVED Requirements

### Requirement: 工位状态卡

**Reason**：工位状态从 overview 常驻展示改为按需观察——集成验证轮运行期在时间轴节点与弹窗内呈现端点健康与实况，日常无需占位 overview。
**Migration**：状态卡语义由 `integration-verify-timeline` 的时间轴节点（容器端点、健康/实况状态）承接；探测结果仍可经 `/api/playgroup/summary` 查询。

### Requirement: viewer 实况（同源反代 iframe）

**Reason**：viewer 实况的消费场景是"观察某个 SPEC 的集成验证过程"，常驻 overview 面板与该场景错位（用户裁决：不能把这个显示在 overview 页）。
**Migration**：同源反代路由 `/api/playgroup/viewer/<endpoint>/` 原样保留，实况入口迁移为集成验证弹窗内「弹出实况窗口」（见 `integration-verify-timeline`），防 SSRF 约束随迁。

### Requirement: JSONL 操作日志时间线

**Reason**：操作日志的消费主体是集成验证轮的过程观察，overview 全局日志时间线被弹窗内的轮次日志尾读取代。
**Migration**：`/api/playgroup/logs/<endpoint>` 保留，弹窗按轮次渲染 JSONL 尾读（坏行跳过计数语义不变）。

### Requirement: 探测语义（registry + describe 双面）

**Reason**：面板移除后探测的消费方变为集成验证车道与观察 API，探测语义随职责整体迁移出本能力。
**Migration**：双面探测（registry 可解析 + describe `installed:true`、TTL 缓存、失败不告警不重试风暴）在 `integration-verify` 能力中原语义重声明；overview 页不再渲染任何 playgroup 区块。
