# add-integration-verify 设计

## Context

- 现状：SPEC 验证为 zero-LLM 机械验证（`core/verify_engine/` 断言执行），通过后即进入 done 判定；playgroup 工位（add-playgroup-integration，已落地）提供容器化工位（`playgroup` CLI：list/create/destroy/exec/drive/describe）与 dashboard 观察面（`core/dashboard/data/playgroup.py` 双面探测、`core/dashboard/routes/playgroup_routes.py` summary/logs/viewer 同源反代、overview 页 `PlaygroupPanel`）。
- 用户裁决（request.md）：overview 面板移除；playgroup 服务于 SPEC 实际验证；新增「集成验证」状态，立项可选声明；done SPEC 可从详情页追加一次性轮；每轮独占容器、多 SPEC 并行；时间轴节点+弹窗观察（VNC 默认收起、点击弹独立窗口）。
- UI 真相源（双通道已立）：`spec/changes/add-integration-verify/prototype/`（vendor 级，React 19.2.7 + antd 6.6.0，用户已批准含 round 1 批注修订）；仓库根 `DESIGN.md` 为 UI 宪法（静态渲染禁动画、tabular-nums、theme.ts 单源 token）。
- 解耦红线（沿用 add-playgroup-integration）：fenix 核心对 playgroup 零 import/子进程/配置硬依赖；playgroup 缺席时其余车道测试全绿。

## Goals / Non-Goals

**Goals:**
- `.spec.yaml` `integration_verify: true` 声明 → 机械验证通过后自动进入 `integrating` 状态并发起集成验证轮。
- done/push SPEC 从详情页手动触发一次性轮（不改既有结论）。
- 每轮独占 playgroup 容器，多轮并行，轮终销毁，孤儿收敛。
- 时间轴集成验证节点 + 弹窗（VNC 入口卡/场景清单/JSONL 尾读/终止与重发起），以原型为准。
- 轮次全留痕：场景判词、JSONL 操作事件、进度实时可查。

**Non-Goals:**
- 不改动 fenixd-playgroup 仓（CLI 能力不足时在其仓单独立项演进）。
- 不做物理机（physical endpoint）集成验证轮（容器工位先行；physical 车道后续按需立项）。
- 不做跨机/远程工位调度；不做 VNC 录像回放存储（末帧+JSONL 回放已满足失败取证）。
- 不改变机械验证（verify_engine）的任何既有行为。

## Decisions

### D1：新状态 `integrating`，轮次为独立台账实体
`core/state_machine.py` `SpecStatus` 新增 `INTEGRATING = "integrating"`。声明 SPEC 的流转：`VERIFIED → INTEGRATING →（轮 passed）→ 既有 done 判定`；轮 failed 时 SPEC 迁移 `INTEGRATING → BUG_FOUND` 衔接既有修复车道（`BUG_FOUND → IMPLEMENTING → … → TESTING → VERIFIED` 修复闭环后自动发起新一轮；`VALID_TRANSITIONS` 相应新增 `INTEGRATING: [DONE, BUG_FOUND]`；同型依据：既有 `TESTING → BUG_FOUND` 机械验证失败落修复车道，`core/state_machine.py:269`）。轮 stopped（用户终止）不判失败——SPEC 停留 `integrating`、done 持续阻塞，经弹窗页脚重新发起新一轮（触发来源记「用户重发」）。**轮是否 gate done 由 SPEC 当前状态决定**：SPEC 处于 `integrating` 时其活跃轮为 gate 轮（passed 才放行 done），done SPEC 的追加/重发轮一律非 gate。done SPEC 手动触发**不迁移状态**——轮次是独立实体（台账 JSON），仅挂时间轴。
*备选：不加状态只加时间轴节点——否决：用户明示要"新的状态"，且 done gate 需要 harness 级阻塞位，纯展示节点挡不住 done 流转。*
轮次台账：`.fenix/iv/<spec>/<轮次>.json`（轮次号、端点、触发来源、状态 running/passed/failed/stopped、场景进度与判词、起止时间），与 `.fenix/runs/` 平级不混用。

### D2：时间轴节点 kind=`"integration-verify"`
对齐 `core/dashboard/data/timeline.py` 的 admin 节点输出模式（:159 字段模式：time/kind/record_kind/...），新 kind 携带 round、endpoint、trigger、elapsed、progress、status。多轮并列按时间排序，无新查询面。

### D3：容器编排仅经 playgroup CLI
发起轮：`playgroup create`（等 SSH 就绪）→ 轮次台账记端点映射 → agent 会话内 `playgroup exec/drive` → 终态 `playgroup destroy` + registry 注销确认。期望端点名 `iv-<spec>-<轮次>` 由车道传入；若 CLI 暂不支持自定义 id，则以台账"轮↔实际端点"映射为准并在轮记录标注（不阻塞，命名收敛到 fenixd-playgroup 仓后续演进）。
孤儿收敛：daemon 启动巡检 registry 中 `iv-` 前缀且无活跃轮对应的端点 → destroy。
*备选：Fenix Harness 直接操作 docker/compose——否决：破坏 CLI 抽象与解耦红线。*

### D4：agent 车道运行体复用 `core/agent_runner/`
集成验证轮 = 一次 daemon 派发的 agent 会话：输入=轮工位指引（调用 skills/fenix-playgroup 的 CLI 面）+ 集成场景清单（SPEC tasks/design 内 `集成场景` 声明；缺省=交付物冒烟清单并在报告注明）；输出=逐场景判词+JSONL 留痕；超时监督对齐既有 agent 超时治理；进度经轮次台账文件实时回写（GUI 轮询读取）。
并发保护：`iv.max_parallel`（默认 2）超限排队，防多容器内存叠加失控。

### D5：dashboard API 走新路由 `core/dashboard/routes/integration_verify_routes.py`
`GET /api/integration-verify/specs/<name>/rounds`（列表+进度）、`POST /api/integration-verify/specs/<name>/trigger`（done 追加）、`POST .../rounds/<n>/stop`（终止）。复用 `playgroup_routes.py` 的 summary/logs/viewer 反代（接口形态不变）。探测承接 `core/dashboard/data/playgroup.py` 双面语义（TTL 缓存、失败不告警）；车道侧探测直调 `playgroup describe --json`（5s 超时窗口）。

### D6：UI 实现按原型锚逐块落
- 时间轴节点与弹窗（`IntegrationVerifyModal`）：布局、组件选型、锚（iv-spec-header / iv-node-integration-running 等 12 锚）以 `prototype/` 为准；失败轮=冻结末帧+日志回放；VNC 入口卡默认收起、`window.open` 弹独立窗口经同源反代。
- done SPEC 头部「触发集成验证」按钮（Popover 语义）+「集成验证（立项声明）」徽标。
- overview 移除 `PlaygroupPanel` 挂载与组件文件；locales（zh-CN/en-US）双语补齐；`core/dashboard/static` 重建 dist。
- 冲突仲裁：实现与原型冲突→无用户裁决以原型为准并升级；裁决记录回填本 SPEC。

### D7：缺席与失败降级
playgroup 缺席/超时 → 轮次 infra 失败落账（原因=工位未安装），不崩核心、不告警风暴；声明 SPEC 在 integrating 状态不受机械验证影响；核心测试套件在无 playgroup 机器上 MUST 全绿（延续 test_core_playgroup_decoupling_guard 思路补集成验证守卫测试）。

## Risks / Trade-offs

- [多容器并行内存叠加] → `iv.max_parallel` 默认 2 + 排队；容器基座镜像直引导 2-5 分钟计入轮次 boot 阶段展示。
- [CLI create 不支持自定义端点 id] → 台账映射兜底 + 命名收敛移交 fenixd-playgroup 仓；不阻塞本 SPEC。
- [agent 会话卡死导致轮悬挂] → 复用 agent 超时监督；超时轮置 stopped 并销毁容器。
- [面板移除伤害既有用户习惯] → 用户明示裁决移除；`/api/playgroup/summary` 等接口保留，数据面可回接。
- [VNC 弹窗被浏览器拦截] → 弹窗由用户点击手势触发（原型已按此交互）；被拦截时入口卡提示手动允许。

## Migration Plan

1. 后端：状态机 + 轮次台账 + 车道运行体 + API 路由（含守卫测试）先行合并；未声明 SPEC 零行为变化。
2. 前端：overview 面板移除与弹窗/按钮同批上线，dist 重建，浏览器端到端验证（面板消失、时间轴节点与弹窗可用）。
3. 回滚：git revert 单 SPEC 提交即可；轮次台账为纯增量文件，回滚无迁移负担。

## Open Questions

- `playgroup create` 自定义端点 id 的支持形态（实现期验证，必要时在 fenixd-playgroup 仓立项 `create --id`；本 SPEC 以台账映射兜底，不阻塞）。
