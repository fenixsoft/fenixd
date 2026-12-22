# ADR-392：集成验证容器编排仅经 playgroup CLI、每轮独占用后即毁

date: 2026-12-04
status: accepted

## Context

集成验证轮需要真实 Windows 工位逐场景实操。Fenix Harness 已有独立仓 fenixd-playgroup 提供容器化工位与其 CLI（ADR-390 确立解耦边界：核心车道零感知、对方仓单向只读）。车道若直操 docker/compose 会突破 CLI 抽象与边界裁定，工位实现一变车道就碎；若多轮共享常驻工位，并行 SPEC 的场景执行会互相污染（桌面状态、安装残留、操作日志串扰），失败归因也不可信。

## Decision

每个集成验证轮独占一个 playgroup 容器（期望端点名 `iv-<spec>-<轮次>`），多轮并行互不共享；容器生命周期操作（create 等 SSH 就绪 / destroy + registry 注销确认）仅经 playgroup CLI 完成，不做 docker/compose 直操；轮终态（passed/failed/stopped）即毁。daemon 启动巡检按 registry `iv-` 前缀且无活跃轮对应收敛孤儿端点，不误分配给新轮。并发上限 `iv.max_parallel`（默认 2）排队防内存叠加。本裁定不推翻 ADR-390：解耦守卫白名单由三件扩为四件（收编 `core/integration_verify.py` 作为车道对 CLI 的消费单点），其余核心车道仍零感知。

## Consequences

轮启动含容器引导 2-5 分钟（计入轮次 boot 阶段展示）；CLI 暂不支持自定义端点 id 时以台账「轮↔实际端点」映射兜底，命名收敛移交 fenixd-playgroup 仓演进；playgroup 缺席机器上整车道 infra 失败降级（不崩核心、不告警风暴）。physical endpoint 与跨机调度留待后续按需立项，届时沿用「每轮独占 + 用后即毁 + 仅经既定通道」同一契约。
