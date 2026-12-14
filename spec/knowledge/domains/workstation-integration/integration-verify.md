# 集成验证车道（真实工位轮次执行）

<!-- knowledge: capability=integration-verify rev=2
     sources=spec/changes/add-integration-verify,spec/changes/add-iv-workstation-flavors -->

SPEC 生命周期内的真实工位集成验证：机械验证证明「断言通过」，集成验证由 LLM agent
会话独占一个 playgroup Windows 容器工位逐场景实操，证明「功能在真实工位上按预期
工作」。车道单点 `core/integration_verify.py`，与机械验证（verify_engine）互不影响。

## 规则

- 立项声明：SPEC 经 `.spec.yaml` `integration_verify: true`（仅接受严格布尔）申请集成验证，非法值在 drafted→ready 提升预检报错拦截；未声明或 false 的 SPEC 全链路行为零差异。
- 自动衔接：声明 SPEC 机械验证全部通过后自动进入 `integrating` 并发起集成验证轮（衔接机制详见 `../verify-pipeline/verify-process-lifecycle.md`）；轮 passed 放行既有 done 判定（与 verified→done 共用同一结算尾段）；轮 failed 迁移 `bug-found` 衔接修复车道，修复闭环重验后自动发起新一轮，done 在修复闭环期间不可达。
- gate 随态判定：轮是否 gate done 由 SPEC 当前状态单一判据决定——SPEC 处于 `integrating` 时其活跃轮为 gate 轮（passed 才放行 done）；done SPEC 的追加/重发轮一律非 gate，仅作追加记录，不改既有 done 状态、结论与历史轮次（裁定见 `adr/ADR-391`）。
- done SPEC 手动触发：已 done/push SPEC 可从详情页发起一次性追加轮（触发来源「done追加」），SPEC 状态不迁移。
- 轮次台账：`.fenix/iv/<spec>/<轮次>.json`（与 `.fenix/runs/` 平级）记录轮次号、容器端点、触发来源（立项声明/done追加/用户重发）、状态、场景进度与逐项判词、起止时间；agent 会话逐场景实时写 `round-<n>.progress.jsonl` 供 GUI 轮询。轮次生命周期 `running → passed | failed | stopped` 独立于 SPEC 状态。
- 触发/终止为单槽信号：dashboard API 只受理——trigger/stop 落 `.fenix/iv/requests/` 单槽信号文件（trigger.json / stop.json），轮执行线程在 daemon 侧消费信号后落地终态与容器销毁；已有未消费信号再受理返回 409，done SPEC 触发在 daemon 未运行/未托管时前置 409（信号无人消费，防单槽永久滞留）；受理不改写轮次台账。
- 用户终止：活跃轮可从 GUI 终止——轮置 stopped（终止非失败判词，不迁 bug-found）、agent 会话中断、容器销毁；立项声明 SPEC 停留 `integrating`、done 持续阻塞，可重新发起（触发来源「用户重发」，仍为 gate 轮）。
- 每轮独占容器：每轮独占一个 playgroup 容器（期望端点名 `iv-<spec>-<轮次>`），多轮并行互不共享互不阻塞；CLI 暂不支持自定义端点 id 时以台账「轮↔实际端点」映射兜底并标注（命名收敛移交 fenixd-playgroup 仓演进）。轮终态（passed/failed/stopped）后 `destroy` 并确认 registry 端点移除；daemon 启动巡检将 registry 中 `iv-` 前缀且无活跃轮对应的孤儿端点销毁，不误分配给新轮。
- 工位形态（add-iv-workstation-flavors）：轮次形态 `windows` / `windows-ssh` / `linux-ssh` / `android` 取值单源常量；来源优先级 = 触发信号显式形态 > 配置 `iv.flavor` > `windows`，自动追加轮不经信号通道只取配置。显式 trigger 参数非法 400；信号/配置非法值回退 `windows` 并留痕（不落 infra 失败）。台账记录本轮 `flavor`（旧台账缺字段按 `windows` 读）。
- 能力门控：`probe_workstation` 返回 `capabilities`（`describe --json` 原样，缺失 `None`）；可用形态 = `windows` ∪ capabilities 中为真的 `windows_ssh` / `linux_ssh` / `android`。判据是 capabilities **出现任一新增能力键**（键存在即可，值可为 false）即视为新版 CLI——新版 `create` 显式传 `--flavor`，旧版 `windows` 调用序列与变更前逐字节一致（MUST NOT 无条件传 `--flavor`）。形态就绪判定复用同一次探测结果，不二次 describe。
- 按形态建轮：`windows` 分配 SSH / viewer / RDP 三端口；`windows-ssh` / `linux-ssh` 仅 SSH 端口（不传 viewer / RDP）；`android` 分配 adb 端口与 viewer 端口。请求形态未就绪时：自动追加轮以 infra 失败落账（原因=工位形态未就绪，不建容器、不重试），手动触发在路由层受理为 200 + `flavor_unavailable`。
- 编排仅经 CLI：容器与工位全部操作仅经 playgroup CLI（list/create/destroy/exec/drive/describe），发起轮 `create` 等 SSH 就绪后记端点映射，不做 docker/compose 直操（裁定见 `adr/ADR-392`）。
- agent 执行：轮 = 一次 daemon 派发的 agent 会话（复用 `core/agent_runner/`，超时监督对齐既有 agent 超时治理，超时轮置 stopped 并销毁容器）；输入=工位指引（fenix-playgroup 技能 CLI 消费面）+集成场景清单；逐场景实操工位（exec 文本通道 / drive 结构化通道）产出 pass/fail 判词与 playgroup JSONL 留痕，`--allow-visual` 截图落 `.history`；场景重试上限后判 fail 并记录失败原因，判词与证据保留。工位指引按轮次形态分支、只注入当前形态段落：`windows` 沿用桌面指引（PowerShell exec / drive / push / kit / run-visible）；`windows-ssh` = PowerShell exec + push，无 drive / run-visible；`linux-ssh` = bash exec（工作目录 `/workspace`，自带 python3）+ push，无 drive / run-visible；`android` = exec 经 adb shell + `playgroup adb` 子命令 + push，无 drive / run-visible / kit。
- 场景清单来源：SPEC tasks/design 内「集成场景」声明；未声明的轮按 SPEC 交付物冒烟清单执行并在报告注明来源。
- 并发上限：`iv.max_parallel`（默认 2）超限排队，防多容器内存叠加失控；容器基座引导时长计入轮次 boot 阶段展示。
- 缺席降级：车道侧双面探测（registry 可解析 + `describe --json` `installed:true`，5s 超时窗）未命中统一「未安装」——轮次 infra 失败落账（注明工位未安装）、不建容器、不重试风暴、不告警；不崩溃、不阻塞与集成验证无关的车道。
- 解耦边界：`core/integration_verify.py` 是 core/ 树内 playgroup CLI 的消费单点（解耦白名单第四件，守卫测试固化，边界裁定见 `adr/ADR-390`）；核心对其余 playgroup 集成模块零感知，playgroup 缺席机器上核心测试套件全绿。

## 代码锚点

- 车道单点：`core/integration_verify.py`（轮次台账 CRUD、并发排队、探测与容器编排 CLI 封装、孤儿收敛、单槽信号读写、`get_lane()` 单例）
- 状态机：`core/state_machine.py`（`INTEGRATING` 注册与 `VALID_TRANSITIONS` / `GATE_TRANSITIONS` 契约）
- 派发衔接：`core/pm_engine/engine.py`（verified→integrating divert、轮终态回调流转）、`core/pm_engine/promotion.py`（声明布尔校验进提升预检）
- dashboard 受理面：`core/dashboard/routes/integration_verify_routes.py`（rounds / trigger / stop 三端点受理语义）
- 守卫测试：`tests/test_integration_verify.py`（台账生命周期/布尔校验/缺席 infra 失败/并发排队/done 追加不改结论/孤儿收敛/终止销毁+解耦守卫镜像）、`tests/test_dashboard_integration_verify.py`（API 语义/时间轴节点/台账损坏容错/integrating 数据面回归）

## 溯源

- 2026-12-04 add-integration-verify（spec/changes/add-integration-verify/） — 新建本页：立项声明与提升预检校验、机械验证后自动追加轮、done SPEC 手动一次性轮、gate 随态判定、轮次台账与单槽信号受理、每轮独占容器 CLI 编排与孤儿收敛、agent 场景执行留痕、并发上限、缺席 infra 降级
- 2026-12-14 add-iv-workstation-flavors（spec/changes/add-iv-workstation-flavors/） — 轮次形态来源与能力门控、按形态建轮与端口分配、未就绪形态降级（自动轮 infra 失败 / 手动轮 200+flavor_unavailable）、台账 flavor 字段、工位指引按形态分支、探测返回 capabilities
