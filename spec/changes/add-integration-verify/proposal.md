# add-integration-verify 提案：新增集成验证车道与时间轴实况观察

## Why

当前 SPEC 验证是 zero-LLM 的纯断言（机械验证），无法证明功能在真实 Windows 工位上按预期工作；playgroup 工位已落地（add-playgroup-integration），但其观察面被放错了位置——overview 页的常驻面板与"工位服务于 SPEC 实际验证"的定位不符。用户需要在 SPEC 生命周期内发起真实工位上的集成验证，并在 GUI 中实时观察验证过程（VNC），多个 SPEC 还要能并行验证。

## What Changes

- **新增「集成验证」车道**：立项时可选声明（`.spec.yaml` `integration_verify: true`）；机械验证通过后自动追加集成验证轮；已 done/push 的 SPEC 可从 SPEC 详情页手动触发追加一轮，不影响既有 done 结论。
- **每轮独占工位容器**：集成验证轮独占一个 playgroup 容器（`iv-<spec>-<轮次>` 形态，轮次结束销毁）；多 SPEC 并行集成验证即多容器并存，互不共享。
- **LLM agent 车道执行**：agent 会话持专用工位与集成场景清单，实际操作 Windows 逐项执行场景；场景进度、操作日志（playgroup JSONL）与判词全程留痕。
- **时间轴实况观察**：运行时间轴新增「集成验证」节点（轮次/状态/容器端点/时长/触发来源，运行中带场景进度条）；点击节点打开弹窗——meta 条 + VNC 实况入口卡（默认收起，点击弹出独立实况窗口）+ 集成场景清单 + 操作日志尾读 + 终止/重新发起操作，形态对齐既有 Agent 运行记录弹窗。
- **移除 overview 页 playgroup 面板**：面板三要求（状态卡 / viewer iframe / JSONL 时间线）随页面移除；探测契约与 viewer 同源反代能力迁入集成验证车道与时间轴弹窗，继续遵守"未安装即隐身、核心零感知"解耦边界。
- **UI 真相源**：弹窗与节点形态以 `spec/changes/add-integration-verify/prototype/`（vendor 级原型，用户已批准，含 round 1 批注修订"VNC 默认收起、点击弹出窗口"）为准。

## Capabilities

### New Capabilities

- `integration-verify`: 集成验证车道核心——立项声明属性与校验、机械验证后追加轮的自动衔接、done SPEC 手动触发一次性轮、每轮独占容器编排（并行不共享、用后即毁）、agent 车道场景执行与留痕、integrating 轮次状态、playgroup 双面探测契约承接与缺席降级。
- `integration-verify-timeline`: dashboard 观察面——时间轴集成验证节点形态、节点弹窗（VNC 入口卡/场景清单/日志尾读/页脚操作）、done SPEC 详情页触发按钮与立项声明徽标、viewer 同源反代复用契约。

### Modified Capabilities

- `playgroup-panel`: overview 页常驻面板整体移除——工位状态卡、viewer 实况 iframe、JSONL 操作日志时间线三个 UI 要求删除；探测语义与 viewer 反代契约由新能力重声明承接。

## Impact

- 核心：`core/state_machine.py`（integrating 轮次状态与流转、done SPEC 追加触发）、daemon 车道派发（集成验证 agent 运行体）、`.spec.yaml` schema/lint（`integration_verify` 声明）。
- dashboard：`core/dashboard/routes/`（触发/轮次状态/进度/终止/重新发起 API）、`core/dashboard/data/timeline.py`（新节点 kind）、`core/dashboard/static/src/pages/spec-detail`（弹窗、触发按钮、徽标）、`overview`（面板移除）。
- 既有 viewer 反代 `/api/playgroup/viewer/<endpoint>/` 与探测模块（`core/dashboard/data/playgroup.py`）被复用，接口形态不变。
- fenixd-playgroup 仓零改动：车道只经既有 playgroup CLI（list/create/destroy/exec/drive/describe）消费工位；容器唯一性以"每轮独占、互不共享"为契约表达，不预设 CLI 形态。解耦红线不变：playgroup 缺席时集成验证不可用（轮次按 infra 失败落账），fenix 核心与其余车道零感知、测试全绿。
- 前端构建产物 `core/dashboard/static/dist/` 需随 UI 变更重建。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/05-verification.md
  - docs/help/guides/08-dashboard.md
  - docs/help/guides/21-playgroup-workstation.md
  - docs/help/reference/18-api-reference.md
knowledge_pages:
  - spec/knowledge/domains/spec-lifecycle/spec-lifecycle-state-model.md
  - spec/knowledge/domains/verify-pipeline/verify-process-lifecycle.md
  - spec/knowledge/domains/workstation-integration/playgroup-panel.md
no_impact: null
```
