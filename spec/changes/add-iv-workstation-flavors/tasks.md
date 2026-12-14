# Tasks: add-iv-workstation-flavors

## Deliverables

```yaml
- path: core/integration_verify.py
  kind: modify
- path: core/dashboard/data/playgroup.py
  kind: modify
- path: core/dashboard/data/timeline.py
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
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: core/dashboard/static/tests/ivFlavorSelector.test.mjs
  kind: new
- path: core/dashboard/static/tests/ivViewerKind.test.mjs
  kind: new
- path: core/dashboard/static/tests/ivNodeActivityAndTriggerLabel.test.mjs
  kind: modify
- path: core/dashboard/static/tests/ivCreatingTextAndVncEntry.test.mjs
  kind: modify
- path: tests/test_integration_verify.py
  kind: modify
- path: tests/test_dashboard_integration_verify.py
  kind: modify
- path: tests/test_dashboard_playgroup.py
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

## 1. 车道与数据面

- [ ] 1.1 `core/integration_verify.py`：新增形态常量 `IV_FLAVORS` 与形态→能力键映射单源；形态解析（触发信号显式形态 > 配置 `iv.flavor` > `windows`，自动追加轮只取配置）；`create_container` 按形态分配端口与传参（`windows` 三端口且仅在 playgroup 上报新能力键时传 `--flavor windows`，未上报时调用序列与既有逐字节一致；`windows-ssh` / `linux-ssh` 仅 `--ssh-port`；`android` 为 `--adb-port` + `--viewer-port`，均带 `--flavor`）；台账新增可选 `flavor` 字段；形态未就绪（能力键不为真）时自动轮以 infra 失败落账（原因=工位形态未就绪，不建容器、不重试）；工位指引文本按轮次形态分支（Windows 桌面沿用现文，`windows-ssh` / `linux-ssh` / `android` 各给出命令面、工作目录、不可用命令与替代路径，只注入当前形态段落）；`tests/test_integration_verify.py` 以注入式 fake CLI 覆盖四形态的调用序列、旧版 playgroup 零变化、能力门控 infra 失败、台账字段与指引分支
- [ ] 1.2 `core/dashboard/data/playgroup.py`：`_public_endpoint` 白名单新增 `flavor`（缺字段输出 `windows`）、`viewer_kind`（vnc | terminal | null）与 `terminal_available`，`capabilities` 布尔键原样透出不补造；`tests/test_dashboard_playgroup.py` 覆盖三类 `viewer_kind` 推导、旧 registry 缺字段与敏感面不透出
- [ ] 1.3 `core/dashboard/routes/integration_verify_routes.py` 的 trigger 端点接受可选查询参数 `flavor`（校验顺序：spec 名 → 项目 → SPEC 状态受理域 → 工位已安装 → 形态合法〔非法 400〕→ 形态就绪〔未就绪 200 + `flavor_unavailable` + `flavor`，不写信号〕→ daemon 托管 → 单槽），受理成功时 `write_trigger_request` 把 `flavor` 写入信号文件；`core/dashboard/data/timeline.py` 的 integration-verify 节点新增 `flavor` 字段输出（旧台账缺字段按 `windows`）；`tests/test_dashboard_integration_verify.py` 覆盖缺省行为零变化、非法形态 400、未就绪 200 + 标志、信号携带形态与节点字段

## 2. 前端观察面

- [ ] 2.1 `core/dashboard/static/src/services/dashboard.ts`：summary 端点类型新增 `flavor` / `viewer_kind` / `terminal_available` 字段，`triggerIntegrationVerify` 增加可选 `flavor` 查询参数，`IvTriggerResponse` 增加 `flavor_unavailable` / `flavor` 字段；轮次与时间轴节点类型增加 `flavor`
- [ ] 2.2 `core/dashboard/static/src/pages/projects/detail.tsx`：「发起集成验证」确认层增加「工位形态」`Select`（选项 = `windows` + summary `capabilities` 为真的形态，显示名 Windows 桌面 / Windows SSH / Linux SSH / Android；缺省取配置缺省值；仅一个可用形态时不渲染选择器，确认层视觉与变更前一致），选择随触发请求提交；响应 `flavor_unavailable` 时提示「该工位形态未就绪」且不发起轮次；新增 `core/dashboard/static/tests/ivFlavorSelector.test.mjs`（选项推导纯函数：仅 windows → 不渲染；含 linux_ssh → 两选项）并沿仓内前端测试惯例可被 esbuild + node 直接执行
- [ ] 2.3 `core/dashboard/static/src/pages/projects/components/IntegrationVerifyModal.tsx`、`IntegrationVerifyInline.tsx`、`SpecTimeline.tsx`：实况页签标题、入口卡文案、弹出窗口标题与节点 meta / 提示文案按 `viewer_kind` 与轮次 `flavor` 取 i18n 键（桌面实况 / 终端实况 / Android 画面；形态显示名；终端形态提示不含 VNC 字样），内嵌帧与弹出窗口继续使用 `ivViewerUrl` 地址单点（终端帧不依赖远端分辨率，沿既有兜底比例）；新增 `core/dashboard/static/tests/ivViewerKind.test.mjs`（文案键映射纯函数）并同步修改 `ivNodeActivityAndTriggerLabel.test.mjs` 与 `ivCreatingTextAndVncEntry.test.mjs` 的受影响断言
- [ ] 2.4 `core/dashboard/static/src/locales/zh-CN.ts` 与 `core/dashboard/static/src/locales/en-US.ts`：新增形态显示名、页签 / 入口卡 / 节点提示 / 未就绪提示的双语键，成对登记、无硬编码直出；遵守 `DESIGN.md`（静态渲染、配色 token 单源、字号阶、antd Select 既有用法）

## 3. 技能面、文档与知识页

- [ ] 3.1 `skills/fenix-playgroup/SKILL.md`：按端点 `flavor`（缺字段按 `windows`）给出四形态的命令面与边界（含 `playgroup adb` 用法与不支持命令的替代路径），探测与回退语义不变
- [ ] 3.2 `docs/help/guides/08-dashboard.md`（「发起集成验证」确认层的工位形态选择、时间轴节点形态 meta、三类实况页签）、`docs/help/guides/21-playgroup-workstation.md`（多形态工位用法：按形态选工位、agent 命令面差异、终端实况）、`docs/help/reference/18-api-reference.md`（trigger 端点 `flavor` 参数与 `flavor_unavailable` 响应）同步修订，保持帮助文档机械检查器（链接 / 锚点 / 哨兵双写）通过
- [ ] 3.3 知识页更新：`spec/knowledge/domains/workstation-integration/integration-verify.md`（形态来源与能力门控、按形态建轮、指引分支、未就绪降级）、`integration-verify-timeline.md`（节点形态、三类实况页签、形态选择器与 trigger 参数）、`playgroup-panel.md`（白名单新字段）、`playgroup-skill.md`（按形态命令面），各页「溯源」段追加本 SPEC 条目
