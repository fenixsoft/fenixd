# Proposal: add-iv-workstation-flavors

## Why

fenixd-playgroup（独立仓）正在新增三种工位形态：`windows-ssh`（与桌面工位共用镜像的纯命令工位）、`linux-ssh`（slim 镜像的 Linux 工位）、`android`（redroid 容器工位），并为无桌面的 SSH/adb 工位提供只读终端实况（fenixd-playgroup 仓 SPEC：add-workstation-flavors / add-android-workstation / add-ssh-terminal-console）。fenixd 侧的集成验证车道与观察面目前只认 Windows 桌面工位：发起轮的 `playgroup create` 固定传 SSH / viewer / RDP 三端口且无 `--flavor`，agent 工位指引只讲 PowerShell 与桌面 drive，dashboard 把一切实况都当 noVNC（页签「桌面实况」、按远端分辨率推导帧尺寸、节点提示「点击查看 VNC 实况」）。用户原话：「新增windows ssh工位、linux ssh工位和android工位，ssh用于无UI交互，纯命令操作的集成测试……对于ssh使用vnc来显示就不合适了，你探索合适的终端显示控件。」澄清裁决「同时改 fenixd dashboard」。

## What Changes

- **轮次工位形态参数**：新增配置键 `iv.flavor`（缺省 `windows`）作为自动追加轮与手动轮的缺省形态；`POST .../trigger` 接受可选查询参数 `flavor`；单槽触发信号携带形态；轮次台账记录 `flavor`。形态可用性由 `playgroup describe --json` 的 `capabilities`（`windows_ssh` / `linux_ssh` / `android`）判定——未就绪形态：自动轮以 infra 失败落账（原因=工位形态未就绪，不建容器），手动触发受理为 200 + `flavor_unavailable`；非法形态名 400。旧版 playgroup（未上报新能力键）等价于仅 `windows` 可用，行为与现状逐字节一致。
- **容器编排按形态**：`create` 传 `--flavor` 并按形态分配端口（`windows`：三端口不变；`windows-ssh` / `linux-ssh`：仅 SSH 端口；`android`：adb + viewer 两端口）；destroy / exec / 探测缺席降级语义不变。
- **观察面形态感知**：`/api/playgroup/summary` 端点白名单新增 `flavor`、`viewer_kind`（vnc | terminal | null）、`terminal_available`；时间轴节点 meta 展示工位形态、提示文案去 VNC 专属措辞；轮次弹窗「实况」页签按 `viewer_kind` 切换标题与文案（桌面实况 / 终端实况 / Android 画面），仍经既有同源反代路径与 `ivViewerUrl` 地址单点打开，终端帧不依赖远端分辨率；发起集成的确认层增加「工位形态」选择（仅一个可用形态时不渲染选择器，视觉零变化）；i18n 双语键成对登记。
- **agent 工位指引按形态**：车道下发给 agent 的工位指引按轮次形态分支（Windows 桌面 / Windows SSH / Linux SSH / Android 的命令面、工作目录、可用与不可用命令及替代路径）。
- **技能面**：`skills/fenix-playgroup/SKILL.md` 按端点 `flavor` 给出命令面与边界。
- **文档与知识页**：Dashboard 操作手册（形态选择与三类实况）、Windows 工位使用指南（多形态用法）、API 参考（trigger 的 `flavor` 参数）、workstation-integration 域四篇知识页。

非目标（本 SPEC）：dashboard 原生 xterm.js 组件（继续以 iframe 嵌入 playgroup 提供的终端页，契约已兼容）；console-serve 等对方仓组件的运维面；Android 画面专用适配（与 noVNC 同路径）；按 SPEC 粒度声明工位形态（`.spec.yaml` 级声明）与配置页 UI；修改 fenixd-playgroup 仓任何文件。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `integration-verify`: 「每轮独占容器编排」按形态建轮与端口分配；「agent 车道场景执行与留痕」工位指引按形态分支；「探测契约承接与缺席降级」新增形态可用性判定与未就绪降级。
- `integration-verify-timeline`: 「时间轴集成验证节点」展示形态并去 VNC 专属措辞；「节点弹窗实况观察（VNC 默认收起、点击弹出）」按 `viewer_kind` 呈现桌面 / 终端 / Android 实况；「done SPEC 触发按钮与立项声明徽标」确认层增加工位形态选择；新增「轮次形态选择受理」要求。
- `playgroup-panel`: 新增「端点形态字段透出」要求（summary 白名单字段）。
- `playgroup-skill`: 「探测式语义（命中统一接口 / 未命中回退）」按端点形态给出命令面。

## Impact

- 后端：`core/integration_verify.py`（形态解析与归一、能力探测字段、能力门控、create 参数、台账字段、工位指引分支）、`core/dashboard/data/playgroup.py`（白名单字段）、`core/dashboard/data/timeline.py`（节点形态字段）、`core/dashboard/data/config_admin.py`（`iv.flavor` 配置缺省回显）、`core/dashboard/routes/integration_verify_routes.py`（trigger `flavor` 参数与信号字段）；测试 `tests/test_integration_verify.py`、`tests/test_dashboard_integration_verify.py`、`tests/test_dashboard_playgroup.py`、`tests/test_dashboard_data.py`。
- 前端：`services/dashboard.ts`、`pages/projects/detail.tsx`（确认层选择器与配置缺省）、`utils/ivFlavor.ts` / `utils/ivViewerKind.ts`（选项与文案纯函数）、`IntegrationVerifyModal.tsx` / `IntegrationVerifyInline.tsx` / `SpecTimeline.tsx`（形态感知文案与页签）、`locales/zh-CN.ts` 与 `locales/en-US.ts`；前端测试 `core/dashboard/static/tests/`（新增 `ivFlavorSelector.test.mjs`、`ivViewerKind.test.mjs`，修改 `ivNodeActivityAndTriggerLabel.test.mjs`、`ivCreatingTextAndVncEntry.test.mjs`）。
- 技能面与文档：`skills/fenix-playgroup/SKILL.md`、`docs/help/guides/08-dashboard.md`、`docs/help/guides/21-playgroup-workstation.md`、`docs/help/reference/18-api-reference.md`、`spec/knowledge/domains/workstation-integration/` 四篇能力页。
- 对 fenixd-playgroup 仓库零改动（ADR-390 单向只读）；新形态的真机联调依赖对方仓三个 SPEC 合并与镜像烘焙——本 SPEC 以能力门控保证对方仓未升级时零行为变化。
- 配置：新增可选键 `iv.flavor`（缺省 `windows`），无迁移。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/08-dashboard.md
  - docs/help/guides/21-playgroup-workstation.md
  - docs/help/reference/18-api-reference.md
knowledge_pages:
  - spec/knowledge/domains/workstation-integration/integration-verify.md
  - spec/knowledge/domains/workstation-integration/integration-verify-timeline.md
  - spec/knowledge/domains/workstation-integration/playgroup-panel.md
  - spec/knowledge/domains/workstation-integration/playgroup-skill.md
no_impact: ""
```
