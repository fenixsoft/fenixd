# Design — add-playgroup-integration

动机见 proposal.md；行为契约见 specs/playgroup-panel 与 specs/playgroup-skill。UI 相关变更遵循仓库根 `DESIGN.md`（宪法），面板视觉沿 dashboard 既有条件模块先例。设计真相源：`docs/plans/2026-12-02-fenixd-playgroup.md` §8/§9。

## Context

fenixd-playgroup 项目已交付可用 Windows 工位：manifest `~/.fenix-playgroup/registry.json`(0600) + `python3 -m playgroup describe --json` 契约 + JSONL 操作日志（`~/.fenix-playgroup/logs/<endpoint>.jsonl`）+ 8006 系 noVNC viewer。Fenix Harness 侧目前零集成。当前实测环境：win11(container, healthy, viewer 127.0.0.1:8007)、physical-192-168-20-119(physical, healthy, 无 viewer)、img-verify(container, unreachable, 容器已停属正常)。

硬约束：fenix 与 playgroup 不得强耦合——fenix 核心车道（daemon、派发、验证、实现）对 playgroup 零感知；playgroup 缺席机器上核心测试全绿；本仓不修改 fenixd-playgroup 仓任何代码（只读消费契约）。

## Goals / Non-Goals

**Goals:**
- dashboard 可观察：工位状态卡 + viewer 实况 + 操作日志时间线，未安装整块隐藏。
- agent 可消费：fenix-playgroup skill 探测式技能面，命中统一接口、未命中回退 win-vm 基线车道。
- SPEC 内置真工位验证场景，用户在 GUI 中实际观察到对 win11 的真实操作留痕。

**Non-Goals:**
- 不做多工位并行调度、工位生命周期管理（create/destroy 留在 playgroup 侧 CLI）。
- 不做 fenixd-playgroup 仓的任何改动；不引入 cua-perception 等视觉栈。
- 不做 daemon 级 playgroup 轮询/告警/自动重试。

## Decisions

**D1 探测双面 + 进程内 TTL 缓存。** registry.json 存在性 + `describe --json`（子进程 5s 超时）两面同时命中才视为已安装；结果进程内缓存 TTL 60s，避免每次面板渲染 spawn 子进程。备选：仅读 registry 文件（快但可能过期，registry 登记不等于服务可用）——否；daemon 常驻探测（违背解耦与零轮询约束）——否。`installed:false`/超时/文件缺失统一映射"未安装"语义。

**D2 面板挂载 overview 页条件区块。** `core/dashboard/static/src/pages/overview/` 新增 `PlaygroupPanel.tsx`，沿 dashboard-embed-mount 先例的条件挂载模式：summary API 返回未安装 → 组件返回 null（整块隐藏）。备选：独立 playgroup 页面——否，v1 信息密度不足以撑独立页，且 overview 是用户动线入口。

**D3 viewer 实况走 dashboard 同源反代。** 新增代理路由 `/api/playgroup/viewer/<endpoint>/`，服务端仅转发到 registry 登记的 viewer 地址（防 SSRF），iframe 同源加载。理由：viewer 端口绑定 127.0.0.1，远程用户（frp 透传 8787 → dashboard）直连不可达；同源反代让 8787 一条通道全通。回退：若 websocket（noVNC）透传实现受阻，iframe 直连 viewer URL 并在 docs 写明远程访问需 frp 为 viewer 端口加透传。备选：前端直连 viewer URL——仅本机可用，否。

**D4 日志时间线：后端尾部读取，前端渲染。** `GET /api/playgroup/logs/<endpoint>` 只读 JSONL 尾部（默认 50 条），坏行跳过并计 skipped；纯 HTTP 拉取（前端进入面板时请求），无 daemon 轮询。备选：SSE 推送——否，v1 无实时性刚需且增加复杂度。

**D5 解耦守卫。** playgroup 数据/路由模块独立于核心车道，`server.py` 仅路由注册级接触；新增守卫测试扫描核心模块树（daemon/派发/验证）断言无 playgroup 集成模块 import；核心测试套件在无 playgroup 环境全绿作为显式验证场景。

**D6 skill 单文件 + 零 install.sh 改动。** `skills/fenix-playgroup/SKILL.md` 单文件承载探测步骤、统一接口用法、`--dump-dir`/`--text-only` 纪律、回退指引与凭据纪律；`install.sh:74-78` 软链循环自动覆盖，人工回退（ln -sfn / 重跑 install.sh）写入 docs。

**D7 真工位验证场景（只读闭环）。** 场景命令在 `/root/fenixd-playgroup` 下执行 `python3 -m playgroup exec win11 -- hostname` 与 `python3 -m playgroup drive win11 -- get_desktop_state`（默认 `--text-only`，不采视觉帧），随后请求 `/api/playgroup/logs/win11` 断言含操作记录、web 场景断言面板渲染时间线。环境不可用走既有 env 豁免握手留痕，不计失败。

## Risks / Trade-offs

- [noVNC websocket 反代不可行] → D3 回退直连 + frp 透传注记；不影响状态卡与时间线交付。
- [registry 0600 属主与 dashboard 进程不一致导致不可读] → 按"未安装"语义降级；docs 注记部署属主要求。
- [JSONL 并发追加产生截断坏行] → 尾部读取容忍坏行、计 skipped；只读不截断。
- [describe 子进程卡死拖慢面板] → 5s 超时 + TTL 缓存 + 未安装语义映射。
- [解耦被后续迭代侵蚀（核心 import playgroup）] → D5 守卫测试固化边界。

## Migration Plan

纯新增，无数据迁移。部署：重启 dashboard 使路由与前端产物生效；重跑 install.sh 或 ln -sfn 注册 skill 软链。回滚：摘除面板挂载与路由注册即可，无状态残留。

## Open Questions

无阻塞项。viewer websocket 反代若实现受阻按 D3 回退执行。
