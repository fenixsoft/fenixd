# Design: add-iv-workstation-flavors

## Context

- Fenix Harness 侧工位集成的现行边界（知识域 workstation-integration，ADR-390/391/392）：`core/integration_verify.py` 是 core/ 树内唯一允许消费 `-m playgroup` CLI 的模块（解耦守卫白名单四件）；容器编排仅经 CLI；viewer 经 dashboard 同源反代（`get_viewer_target` SSRF 白名单）且只放行 GET/HEAD 与 WebSocket 隧道；dashboard 自身嵌入 dsh web 时桥只注册一条固定 WS 路由（`/api/playgroup/viewer/websockify?endpoint=<id>` → 改写回动态路径）；观察面 UI 真相源为 add-integration-verify 的 vendor 原型，界面以 `DESIGN.md` 为宪法。
- 现行调用序列：`create --name <期望名> --project <项目> --ssh-port A --viewer-port B --rdp-port C --wait-timeout 600 [--base-image X]`（`core/integration_verify.py` `create_container`）；trigger API 不带形态；轮次台账 `.fenix/iv/<spec>/<轮次>.json` 无形态字段；summary 端点白名单为 `id/kind/health/viewer_available/driver_daemon`。
- 对方仓契约（进行中）：`create --flavor {windows,windows-ssh,linux-ssh,android}`，SSH 形态下 `--viewer-port` / `--rdp-port` 接受但告警忽略，android 以 `--adb-port` + `--viewer-port` 建轮；端点新增 `flavor` / `terminal` 字段与 `capabilities.{windows_ssh,linux_ssh,android,terminal}`；终端页沿用「页面在 viewer 基址根 + WS 名 `websockify` + `view_only` / `path` 查询参数」契约，对 `ivViewerUrl` 现有拼装零改动可嵌。
- 主树现场：`core/dashboard/data/timeline.py` 与多个 IV 前端文件存在他人未提交 WIP；其中 `VncLiveFrame.tsx` / `utils/vncFrame.ts` 亦为未提交文件（HEAD 不含）。本 SPEC 实现于独立 worktree，合并时以既有 merge-back 纪律处理。

## Goals / Non-Goals

**Goals:**
- 集成验证轮可按形态建轮，缺省路径逐字节不变。
- 观察面对三类实况（桌面 noVNC / 只读终端 / Android 画面）形态感知，不出现 VNC 专属措辞错配。
- agent 工位指引与技能面覆盖四形态的命令面与边界。
- 能力门控：对方仓未升级时零行为、零视觉变化。

**Non-Goals:**
- dashboard 原生 xterm.js 组件、console-serve 运维、Android 专用适配、SPEC 级形态声明、配置页 UI、改对方仓文件。

## Decisions

1. **形态来源与优先级**：轮次形态 = 触发信号显式 `flavor` > 配置 `iv.flavor` > `windows`。自动追加轮（立项声明 divert，不经信号通道）只取配置；手动触发轮（详情页「发起集成验证」= done 追加、弹窗「重新发起」= integrating 重发）以触发信号形态为显式来源，确认层选择经同一信号下发。形态名集合单源常量 `IV_FLAVORS = ("windows", "windows-ssh", "linux-ssh", "android")`、形态→能力键映射表与取值归一助手（非法/缺失 → 配置 → `windows`，非法值留痕）落在 `core/integration_verify.py`（CLI 消费单点，守住解耦白名单）。能力信息随 `probe_workstation` 一并返回：新增 `capabilities` 字段（`describe --json` 原样，缺失为 `None`），车道建轮与 trigger 路由共用同一次探测结果，不新增第二次 describe 调用。
2. **能力门控（capability gating）是兼容性的支点**：可用形态 = {`windows`} ∪ {`describe.capabilities` 中为真的形态键}。`describe` 输出无任何新能力键（旧版 playgroup）⇒ 仅 `windows` 可用 ⇒ create 调用序列 MUST NOT 含 `--flavor`（与变更前逐字节一致）、前端 MUST NOT 渲染形态选择器。判据是 `capabilities` 是否出现任一新增键（键存在即新版 CLI，值可为 false），不是能力值为真。备选「无条件传 `--flavor windows`」被否：旧版 CLI 会以 unrecognized argument 非零退出，把既有轮次全部打成 infra 失败。
3. **create 参数按形态表驱动**：`windows`（新 playgroup）= 既有三端口 + `--flavor windows`；`windows-ssh` / `linux-ssh` = 仅分配并传 `--ssh-port` + `--flavor`；`android` = `--adb-port` + `--viewer-port` + `--flavor`。车道创建闭包把本轮形态与「capabilities 是否含任一新增键」一并传入 `create_container`（避免 create 段二次 describe）。等待预算、串行 create 锁、销毁与孤儿收敛路径不变（CLI 内部按形态处理）。
4. **trigger 形态经查询参数传递**（`?project=&flavor=`）：与既有 `?project=` 同形态，路由层 `query` 已解析，不引入请求体解码分支；受理成功时单槽信号 `trigger.json` 新增 `flavor` 字段，车道消费端读信号形态 > 配置 > `windows`。校验顺序：spec 名合法性 → 项目存在 → SPEC 状态受理域 → 工位已安装 → 形态合法性（400）→ 形态就绪（200 + `flavor_unavailable`）→ daemon 托管 → 单槽。就绪判定复用同一次 `probe_workstation` 返回的 `capabilities`。
5. **观察面以 `viewer_kind` 单点驱动**：数据层 `_public_endpoint` 按 registry 的 `flavor` / `viewer` / `terminal` 推导 `viewer_kind`：`windows` / `android` 且有 viewer → `vnc`；`windows-ssh` / `linux-ssh` 且有 viewer → `terminal`；无 viewer → null。终端页地址由 registry 的 `viewer` 字段承载（与「页面在 viewer 基址根」契约一致），`terminal_available` 独立表示 `terminal` 字段已登记。并透出 `flavor` / `terminal_available`；前端只消费 `viewer_kind`，不在组件里重复推导。页签标题、入口卡与节点提示文案按 kind 取 i18n 键（双语成对），文案键映射纯函数落 `core/dashboard/static/src/utils/ivViewerKind.ts`。终端帧复用 `VncLiveFrame`（xterm.js DOM 渲染无 canvas → 读不到远端分辨率 → 既有 16:9 兜底生效），不新增组件；worktree 基线缺该组件时按 Risks 的降级路径实现。弹出窗口仍走 `ivViewerUrl`（终端页接受 `view_only=1` 与 `path`）。
6. **工位指引按形态分支、文件化不变**：`core/integration_verify.py` 内的工位指引文本按轮次形态选取段落（Windows 桌面沿用现文；其余三形态给出命令面、工作目录、不可用命令与替代路径），保持「提示词层效率治理」的既有纪律（只注入当前形态所需段落）。
7. **界面改动范围 = 小范围局部修改，不出原型**：确认层形态选项来自 `/api/playgroup/summary` 的 `capabilities`（`windows_ssh` → `windows-ssh`、`linux_ssh` → `linux-ssh`、`android` → `android`；映射纯函数落 `core/dashboard/static/src/utils/ivFlavor.ts`）；详情页加载时拉取 summary，失败/未安装按仅 `windows` 处理。缺省选中配置值——配置 `iv.flavor` 经 `/api/config` 生效视图新增的 `iv.flavor` 回显（`core/dashboard/data/config_admin.py` `read_effective_config`，非法/缺失归一为 `windows`）；配置值不在可用选项内时回退 `windows`。仅一个可用形态时保持现 `Popconfirm` 路径与请求形态逐字节不变；多形态时以受控 `Modal` 承载 `Select`（antd `Popconfirm` 内嵌 Select 的下拉在弹层外点击会收起确认层，属既有陷阱族，不采用）。页签与节点文案键替换，均沿用 add-integration-verify 原型定稿的布局与组件语言。设计约束以仓库根 `DESIGN.md` 为准（静态渲染红线、配色 token 单源、字号阶、antd 陷阱族、i18n 双语成对）；本 SPEC 无偏离宪法的条款。
8. **台账与时间轴字段增量**：轮次台账新增可选 `flavor`（旧台账缺字段按 `windows` 读），时间轴 integration-verify 节点新增 `flavor` 字段输出；detail 页与弹窗仅做展示。

## Risks / Trade-offs

- [对方仓三 SPEC 未合并即实现本 SPEC] → 能力门控使新形态不可选、不可建，零行为变化；合并后无需改 Fenix Harness 即自动出现新形态。
- [终端页在 dsh 嵌入态依赖桥固定 WS 路由] → 终端页 WS 名即 `websockify` 且接受 `path` 参数，契约由对方仓保证；前端不改 `ivViewerUrl`。
- [Android 首启 40–90 秒、超出观察预期] → 等待预算沿用 `IV_ROUND_SSH_WAIT_SECONDS`（600s）；节点 boot 阶段展示不变。
- [手动触发选择形态与 SPEC 实际目标平台不符] → 文档明示选择语义；缺省仍为配置值（再缺省 `windows`）。
- [主树相关文件有他人 WIP] → 实现在 worktree；merge-back 冲突按既有纪律处理，不触碰他人未提交改动。
- [VncLiveFrame / utils/vncFrame 是主树并行未提交 WIP（HEAD 不含）] → 实现 worktree 基线可能没有二者：任务 2.3 以实现时 worktree 为准——存在则复用；缺失则以普通 iframe + 固定兜底比例实现终端帧，仍只经 `ivViewerUrl` 取址，不新造第二套地址拼装；合回按既有 merge-back WIP 纪律处理。
- [自动轮配置了未就绪形态] → infra 失败落账原因明确（工位形态未就绪），不重试风暴、不告警；配置/信号中的非法形态名回退 `windows` 并留痕（显式 trigger 参数仍 400）。

## Migration Plan

合并即生效、零迁移：未配置 `iv.flavor` 且对方仓未升级时，调用序列与界面逐字节不变。启用：对方仓合并并烘焙镜像后，配置 `iv.flavor`（可选）或在触发确认层选择形态。回退 = 移除配置键（回落 `windows`）。

## Open Questions

- 是否需要按 SPEC 声明集成验证形态（如 `.spec.yaml` `integration_verify_flavor`）——留待用户需求明确后另立 SPEC。
