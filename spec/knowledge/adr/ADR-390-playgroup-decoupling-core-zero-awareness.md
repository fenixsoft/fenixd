# ADR-390：fenix-playgroup 集成解耦边界——核心车道零感知、外部仓只读消费

date: 2026-12-04
status: accepted

## Context

fenixd-playgroup（独立仓）交付可用的 Windows 测试工位（registry manifest + `playgroup describe/exec/drive --json` CLI 契约 + JSONL 操作日志 + 8006 系 noVNC viewer），Fenix Harness 侧需要集成：用户要在 dashboard 观察工位状态与操作留痕，agent 要有统一的可选技能面消费工位。集成若渗入核心车道，playgroup 缺席的机器将出现核心功能受损与测试受染，两个仓库的演进也会互相锁死；反之若集成面各自为政地散落，边界会被后续迭代无声侵蚀。

## Decision

fenix 核心车道（daemon、派发、验证、实现）对 playgroup 零感知：无 import、无子进程调用、无配置硬依赖。集成收敛为两个边缘面——dashboard playgroup 条件面板（未安装整块隐藏）与 fenix-playgroup 探测式技能面（未命中回退 win-vm 基线车道）；core/ 树内允许引用 playgroup 集成模块的文件白名单仅三件（数据模块、路由模块、server.py 注册级接触），边界由守卫测试机械固化（import 扫描 + `-m playgroup` CLI 字面量扫描 + 空 HOME 缺席环境核心测试抽样全绿）。Fenix Harness 对 fenixd-playgroup 仓单向只读消费既有契约，MUST NOT 修改对方仓任何文件；工位生命周期管理（create/destroy）与多工位调度留在对方仓 CLI。一切探测失败统一映射「未安装」语义（API 200 + 空载荷 / 面板隐藏 / skill 回退），缺席机器零告警、零重试风暴、零 daemon 级后台任务。

## Consequences

playgroup 缺席的机器上 fenix 核心测试全绿、功能无损；集成面可整体摘除回滚，无状态残留。代价是集成面刻意受限：Fenix Harness 侧不做 daemon 级工位轮询、告警、自动重试与调度编排，可观测性依赖面板按需拉取与 skill 按需探测，实时性让位于解耦纯度。后续任何 SPEC 若要让核心车道消费 playgroup，必须显式推翻本裁定并同步放宽守卫白名单，不得旁路。
