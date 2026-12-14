# Tasks: add-iv-workstation-flavors

## Deliverables

```yaml
- path: core/integration_verify.py
  kind: modify
- path: core/dashboard/data/playgroup.py
  kind: modify
- path: core/dashboard/data/timeline.py
  kind: modify
- path: core/dashboard/data/config_admin.py
  kind: modify
- path: core/dashboard/routes/integration_verify_routes.py
  kind: modify
- path: core/dashboard/static/src/services/dashboard.ts
  kind: modify
- path: core/dashboard/static/src/pages/projects/detail.tsx
  kind: modify
- path: core/dashboard/static/src/pages/projects/components/IntegrationVerifyModal.tsx
  kind: modify
- path: core/dashboard/static/src/pages/projects/components/IntegrationVerifyInline.tsx
  kind: modify
- path: core/dashboard/static/src/pages/projects/components/SpecTimeline.tsx
  kind: modify
- path: core/dashboard/static/src/utils/ivFlavor.ts
  kind: new
- path: core/dashboard/static/src/utils/ivViewerKind.ts
  kind: new
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: core/dashboard/static/tests/ivFlavorSelector.test.mjs
  kind: new
- path: core/dashboard/static/tests/ivViewerKind.test.mjs
  kind: new
- path: tests/test_integration_verify.py
  kind: modify
- path: tests/test_dashboard_integration_verify.py
  kind: modify
- path: tests/test_dashboard_playgroup.py
  kind: modify
- path: tests/test_dashboard_data.py
  kind: modify
- path: skills/fenix-playgroup/SKILL.md
  kind: modify
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: docs/help/guides/21-playgroup-workstation.md
  kind: modify
- path: docs/help/reference/18-api-reference.md
  kind: modify
- path: spec/knowledge/domains/workstation-integration/integration-verify.md
  kind: modify
- path: spec/knowledge/domains/workstation-integration/integration-verify-timeline.md
  kind: modify
- path: spec/knowledge/domains/workstation-integration/playgroup-panel.md
  kind: modify
- path: spec/knowledge/domains/workstation-integration/playgroup-skill.md
  kind: modify
```

> 实现提示（2026-12-14 人工裁决留痕）：上一轮实现成果完整保留在分支 `fenix/add-iv-workstation-flavors-1797236537`（tip `1905c32b2`），仅因本 SPEC 交付物声明过宽（误含主树未入库的他人 WIP 测试文件）被守卫阻塞、未合并；声明已修正。本轮可优先 `git merge --no-edit fenix/add-iv-workstation-flavors-1797236537` 复用其成果，再逐任务核对、跑受影响测试，按现行声明收工。

## 1. 车道与数据面

- [ ] 1.1 `core/integration_verify.py`：新增形态常量 `IV_FLAVORS`、形态→能力键映射表与公共归一助手（显式参数非法 → 400 由路由负责；信号/配置中的非法值 → 回配置再回 `windows` 并留痕）；形态解析（触发信号显式形态 > 配置 `iv.flavor` > `windows`，自动追加轮只取配置）；`probe_workstation` 返回新增 `capabilities`（`describe --json` 原样，缺失 `None`），车道与 trigger 路由复用同一探测结果；`create_container` 按形态分配端口与传参（`windows` 三端口且仅在 `capabilities` 出现任一新增能力键时传 `--flavor windows`，未出现时调用序列与既有逐字节一致；`windows-ssh` / `linux-ssh` 仅 `--ssh-port`；`android` 为 `--adb-port` + `--viewer-port`，均带 `--flavor`）；车道创建闭包把本轮形态与「capabilities 是否含任一新增键」传入 `create_container`（不二次 describe）；台账新增可选 `flavor` 字段；形态未就绪（能力键不为真）时自动轮以 infra 失败落账（原因=工位形态未就绪，不建容器、不重试）；工位指引文本按轮次形态分支（Windows 桌面沿用现文，`windows-ssh` / `linux-ssh` / `android` 各给出命令面、工作目录、不可用命令与替代路径，只注入当前形态段落）；`tests/test_integration_verify.py` 以注入式 fake CLI 覆盖四形态的调用序列、旧版 playgroup 零变化、能力门控 infra 失败、非法配置/信号回退、台账字段、指引分支与 `probe_workstation` 新返回形状
- [ ] 1.2 `core/dashboard/data/playgroup.py`：`_public_endpoint` 白名单新增 `flavor`（缺字段输出 `windows`）、`viewer_kind`（`windows` / `android` 且有 viewer → `vnc`；`windows-ssh` / `linux-ssh` 且有 viewer → `terminal`；无 viewer → null）与 `terminal_available`（端点登记 `terminal` 即为 true；终端页地址由 `viewer` 字段承载），`capabilities` 布尔键原样透出不补造；`tests/test_dashboard_playgroup.py` 覆盖三类 `viewer_kind` 推导、SSH 端点缺 viewer 的 null、旧 registry 缺字段与敏感面不透出（既有端点键集精确断言同步更新）
- [ ] 1.3 `core/dashboard/routes/integration_verify_routes.py` 的 trigger 端点接受可选查询参数 `flavor`（校验顺序：spec 名 → 项目 → SPEC 状态受理域 → 工位已安装 → 形态合法〔非法 400〕→ 形态就绪〔未就绪 200 + `flavor_unavailable` + `flavor`，不写信号；就绪判定读同一次 `probe_workstation` 的 `capabilities`〕→ daemon 托管 → 单槽），受理成功时 `write_trigger_request` 把 `flavor` 写入信号文件；`core/dashboard/data/timeline.py` 的 integration-verify 节点新增 `flavor` 字段输出（旧台账缺字段按 `windows`）；`tests/test_dashboard_integration_verify.py` 覆盖缺省行为零变化、非法形态 400、未就绪 200 + 标志、信号携带形态与节点字段
- [ ] 1.4 `core/dashboard/data/config_admin.py`：`read_effective_config` 新增 `iv.flavor` 回显（lazy import `core.integration_verify` 的形态归一助手，沿 `timeline.py` 先例；非法/缺失 → `windows`；不新增设置页 UI），供详情页确认层取配置缺省；`tests/test_dashboard_data.py` 覆盖回显与非法值归一

## 2. 前端观察面

- [ ] 2.1 `core/dashboard/static/src/services/dashboard.ts`：summary 端点类型新增 `flavor` / `viewer_kind` / `terminal_available` 字段，`triggerIntegrationVerify` 增加可选 `flavor` 查询参数，`IvTriggerResponse` 增加 `flavor_unavailable` / `flavor` 字段，`ConfigData` 增加 `iv?: { flavor?: string }`；轮次与时间轴节点类型增加 `flavor`
- [ ] 2.2 `core/dashboard/static/src/pages/projects/detail.tsx`：详情页加载时拉取 `getPlaygroupSummary()`（失败/未安装按仅 `windows` 处理，不渲染选择器、触发路径保持既有未安装提示）；「发起集成验证」确认层增加「工位形态」选择——选项由纯函数 `core/dashboard/static/src/utils/ivFlavor.ts` 从 `capabilities` 推导（`windows` + `windows_ssh`→`windows-ssh`、`linux_ssh`→`linux-ssh`、`android`→`android`），缺省选中 `getConfig(name).iv.flavor`（不在可用选项内回退 `windows`）；仅一个可用形态时保持现 `Popconfirm` 路径与请求形态逐字节不变，多形态时以受控 `Modal` 承载 `Select`（不把 Select 塞进 `Popconfirm`——下拉在弹层外点击会收起确认层）；选择随触发请求 `flavor` 提交；响应 `flavor_unavailable` 时提示「该工位形态未就绪」且不发起轮次；新增 `core/dashboard/static/tests/ivFlavorSelector.test.mjs`（capability→形态映射、仅 windows → 不渲染、配置缺省选中、配置越界回退 `windows`）并沿仓内前端测试惯例可被 esbuild + node 直接执行
- [ ] 2.3 `core/dashboard/static/src/pages/projects/components/IntegrationVerifyModal.tsx`、`IntegrationVerifyInline.tsx`、`SpecTimeline.tsx`：实况页签标题、入口卡文案、弹出窗口标题与节点 meta / 提示文案按 `viewer_kind` 与轮次 `flavor` 取 i18n 键（桌面实况 / 终端实况 / Android 画面；形态显示名；终端形态提示不含 VNC 字样），文案键映射纯函数落 `core/dashboard/static/src/utils/ivViewerKind.ts`；内嵌帧与弹出窗口继续使用 `ivViewerUrl` 地址单点（终端帧不依赖远端分辨率，沿既有兜底比例）；`VncLiveFrame` 复用前提以实现时 worktree 基线为准——存在 `core/dashboard/static/src/pages/projects/components/VncLiveFrame.tsx` 与 `core/dashboard/static/src/utils/vncFrame.ts` 则复用，缺失则以普通 iframe + 固定兜底比例实现终端帧（仍只经 `ivViewerUrl` 取址，不新造第二套地址拼装）；新增 `core/dashboard/static/tests/ivViewerKind.test.mjs`（文案键映射纯函数）；对分支上已入库且断言受本次改动影响的既有前端测试同步修正（以分支 HEAD 实际存在的测试文件为准，主树未入库的他人 WIP 测试文件不属本 SPEC 交付面）；弹窗页脚「重新发起集成验证」与详情页头部共用同一形态选项 / 缺省推导（复用 `utils/ivFlavor.ts` 与受控确认层，单形态时保持现行为），选择随重发请求 `flavor` 提交
- [ ] 2.4 `core/dashboard/static/src/locales/zh-CN.ts` 与 `core/dashboard/static/src/locales/en-US.ts`：新增形态显示名、页签 / 入口卡 / 节点提示 / 未就绪提示的双语键，成对登记、无硬编码直出；遵守 `DESIGN.md`（静态渲染、配色 token 单源、字号阶、antd Select 既有用法）

## 3. 技能面、文档与知识页

- [ ] 3.1 `skills/fenix-playgroup/SKILL.md`：按端点 `flavor`（缺字段按 `windows`）给出四形态的命令面与边界（含 `playgroup adb` 用法与不支持命令的替代路径），探测与回退语义不变
- [ ] 3.2 `docs/help/guides/08-dashboard.md`（「发起集成验证」确认层的工位形态选择、时间轴节点形态 meta、三类实况页签）、`docs/help/guides/21-playgroup-workstation.md`（多形态工位用法：按形态选工位、agent 命令面差异、终端实况、`iv.flavor` 配置键）、`docs/help/reference/18-api-reference.md`（trigger 端点 `flavor` 参数与 `flavor_unavailable` 响应）同步修订，保持帮助文档机械检查器（链接 / 锚点 / 哨兵双写）通过
- [ ] 3.3 知识页更新：`spec/knowledge/domains/workstation-integration/integration-verify.md`（形态来源与能力门控、按形态建轮、指引分支、未就绪降级、探测返回 capabilities）、`integration-verify-timeline.md`（节点形态、三类实况页签、形态选择器与 trigger 参数）、`playgroup-panel.md`（白名单新字段）、`playgroup-skill.md`（按形态命令面），各页「溯源」段追加本 SPEC 条目
