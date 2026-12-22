## Why

fenixd-playgroup 项目已交付可用的 Windows 工位（`~/.fenix-playgroup/registry.json` + `playgroup describe/exec/drive --json` 契约，镜像已烘焙），但 Fenix Harness 侧对它零集成：用户在 dashboard 看不到工位状态与操作留痕，agent 也没有统一的可选技能面去消费工位。设计真相源 `docs/plans/2026-12-02-fenixd-playgroup.md` §8/§9 已定稿集成契约与面板构成，属 M3 里程碑内容，现在落地。

## What Changes

- 新增 dashboard **playgroup 条件模块**（overview 页条件面板）：探测 `~/.fenix-playgroup/registry.json` 与 `playgroup describe --json`，命中则渲染工位状态卡 + 8006 viewer 实况 iframe + JSONL 操作日志时间线；未安装/损坏时整块隐藏（或空态），不报错、不崩溃、不拖慢首屏。
- 新增后端只读数据面：`playgroup describe --json` 探测 + `~/.fenix-playgroup/logs/<endpoint>.jsonl` 日志读取的 API 路由（子进程调用带超时，坏事件容忍）。
- 新增 **fenix-playgroup skill**（`skills/fenix-playgroup/SKILL.md`）：探测式可选技能面——registry 命中则经统一接口消费工位（exec/drive/describe），未命中回退基线车道（win-vm skill 语义）；随 `install.sh` 既有软链循环分发。
- 新增文档：docs/help 指南页（工位消费方式、面板语义、软链注册人工步骤回退）+ 注册 `HELP_DOC_ORDER`。
- **解耦硬约束（贯穿全部交付）**：fenix 核心车道（daemon、派发、验证、实现）对 playgroup 零感知——无 import、无子进程依赖、无配置硬依赖；playgroup 缺席的机器上 fenix 核心测试全绿；本仓不改动 fenixd-playgroup 仓任何代码（只读消费其既有契约）。
- SPEC 内置**真工位验证场景**：实际对 win11 工位执行只读 `exec`（文本命令）与 `drive`（无障碍树）操作，并在 dashboard 面板中可见这些操作的时间线留痕——满足"用户能在 GUI 中实际观察到具体工作"的立项要求。

## Capabilities

### New Capabilities
- `playgroup-panel`: dashboard playgroup 条件模块——探测语义（registry + describe 双面）、工位状态卡、viewer iframe 实况、JSONL 操作日志时间线、未安装/损坏时的整块隐藏与空态、API 路由契约（超时/坏事件容忍/只读）、i18n 双语键。
- `playgroup-skill`: fenix-playgroup skill 文件——探测式可选技能面语义（命中走统一接口、未命中回退 win-vm 基线车道）、零硬依赖边界、软链分发与人工注册回退步骤。

### Modified Capabilities
<!-- 无：本变更为纯新增集成面，不改变任何既有能力的 spec 级行为；overview 页挂载新面板属于新增条件模块而非修改既有面板需求。 -->

## Impact

- 后端：`core/dashboard/data/` 新增 playgroup 数据模块；`core/dashboard/routes/` 新增 playgroup 路由；`core/dashboard/server.py` 注册路由与 `HELP_DOC_ORDER`。
- 前端：`core/dashboard/static/src/pages/overview/` 新增 PlaygroupPanel 条件组件并挂载；`src/locales/zh-CN.ts` / `en-US.ts` 新增双语键。
- 分发：`skills/fenix-playgroup/SKILL.md`（`install.sh:74-78` 软链循环自动覆盖，无需改 install.sh）。
- 文档：`docs/help/guides/21-playgroup-workstation.md` 新页。
- 测试：`tests/test_dashboard_playgroup.py` 新增（含 playgroup 缺席环境的回退/隐藏用例）。
- 外部契约（只读消费，不修改）：`~/.fenix-playgroup/registry.json`(0600)、`playgroup describe/exec/drive --json`、`~/.fenix-playgroup/logs/<endpoint>.jsonl`、8006 系 viewer HTTP 端口。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/08-dashboard.md               # 增补 playgroup 条件面板小节（面板可见性说明）
knowledge_pages: []
no_impact: ""
# 注：新建指南页 docs/help/guides/21-playgroup-workstation.md 为本 SPEC 实现交付物，
# 在 tasks.md ## Deliverables 中声明（kind: new），不进 impacted_docs（存在性门只收主树既有文档）。
```
