## Deliverables

```yaml
- path: core/integration_verify.py
  kind: new
- path: core/state_machine.py
  kind: modify
- path: core/tui_format.py
  kind: modify
- path: core/dashboard/data/timeline.py
  kind: modify
- path: core/dashboard/routes/integration_verify_routes.py
  kind: new
- path: core/dashboard/server.py
  kind: modify
- path: core/dashboard/static/src/pages/projects/detail.tsx
  kind: modify
- path: core/dashboard/static/src/pages/projects/components/SpecTimeline.tsx
  kind: modify
- path: core/dashboard/static/src/pages/projects/listFilters.ts
  kind: modify
- path: core/dashboard/static/src/services/dashboard.ts
  kind: modify
- path: core/dashboard/static/src/pages/projects/components/IntegrationVerifyModal.tsx
  kind: new
- path: core/dashboard/static/src/pages/overview/index.tsx
  kind: modify
- path: core/dashboard/static/src/pages/overview/components/PlaygroupPanel.tsx
  kind: delete
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: tests/test_integration_verify.py
  kind: new
- path: tests/test_dashboard_integration_verify.py
  kind: new
- path: docs/help/guides/05-verification.md
  kind: modify
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: docs/help/guides/21-playgroup-workstation.md
  kind: modify
- path: docs/help/reference/18-api-reference.md
  kind: modify
- path: spec/knowledge/domains/spec-lifecycle/spec-lifecycle-state-model.md
  kind: modify
- path: spec/knowledge/domains/verify-pipeline/verify-process-lifecycle.md
  kind: modify
- path: spec/knowledge/domains/workstation-integration/playgroup-panel.md
  kind: modify
- path: core/dashboard/static/dist/index.html
  kind: reference
```

## 1. 核心轮次台账与状态机

- [x] 1.1 新建 `core/integration_verify.py`：轮次台账 CRUD（`.fenix/iv/<spec>/<轮次>.json`：轮次号/端点/触发来源立项声明|done追加|用户重发/状态 running→passed|failed|stopped/场景清单与逐项判词/起止时间/进度）、`iv.max_parallel` 并发排队（默认 2）、双面探测承接（`playgroup describe --json` 5s 超时窗口，超时/`installed:false`/registry 缺失统一"未安装"语义）、孤儿端点巡检收敛（registry `iv-` 前缀且无活跃轮对应→销毁）、用户终止语义（stopped+销毁）
- [x] 1.2 `core/state_machine.py` 新增 `SpecStatus.INTEGRATING = "integrating"` 并注册进 `ALL`：声明 SPEC（`.spec.yaml` `integration_verify: true`，布尔校验进提升预检）机械验证通过后自动迁移 `VERIFIED→INTEGRATING` 并发起轮；轮 passed 后恢复既有通过后流转；轮 failed 迁移 `INTEGRATING→BUG_FOUND` 衔接既有修复车道（修复闭环后自动发起新一轮）；轮 stopped SPEC 停留 `integrating` 经重新发起恢复（design D1）；未声明 SPEC 的全部流转路径与现状零差异（回归断言）
- [x] 1.3 轮次容器编排：发起轮经 `playgroup create`（期望端点名 `iv-<spec>-<轮次>` 传入，CLI 不支持自定义 id 时台账记录实际端点映射并标注）、终态经 `playgroup destroy` 并确认 registry 端点移除、崩溃重启后孤儿收敛接管；全部操作仅经 playgroup CLI，playgroup 缺席时轮次 infra 失败落账（原因=工位未安装）且不抛未捕获异常
- [x] 1.4 新建 `tests/test_integration_verify.py`：台账生命周期与判词写入、声明布尔校验拒绝非法值、缺席 infra 失败、并发排队上限、done SPEC 追加轮不改变既有状态与结论、孤儿端点收敛、终止轮销毁容器；探测与 CLI 调用以参数注入 fake 便于无 playgroup 环境测试；延续 `tests/test_core_playgroup_decoupling_guard.py` 补集成验证解耦守卫（design D7）
- [x] 1.5 `core/tui_format.py` `STATUS_ICONS` 单点补 `integrating` 图标（该单点注释明令新增状态须三份 CLI 报告同步；消费方均 `.get(status, "❓")` 兜底，缺条目仅降级不崩溃）

## 2. Agent 车道运行体与派发衔接

- [x] 2.1 集成验证轮运行体（复用 `core/agent_runner/`）：会话输入=工位指引（skills/fenix-playgroup 的 CLI 消费面）+集成场景清单（取 SPEC tasks/design 中「集成场景」声明，缺省回退交付物冒烟清单并在报告注明来源）；逐场景实际操作工位（exec/drive）产出 pass/fail 判词、JSONL 留痕与截图落 `.history`；进度实时回写轮次台账；场景失败重试上限后判 fail 并记录失败原因；超时监督对齐既有 agent 超时治理，超时轮置 stopped
- [x] 2.2 daemon 派发衔接：机械验证全通过→声明 SPEC 自动发起集成验证轮；轮终态回调→状态机流转（design D1）；done SPEC 手动触发走同一运行体、轮次标 done追加 来源且不触碰 SPEC 状态

## 3. Dashboard API 与时间轴节点

- [x] 3.1 新建 `core/dashboard/routes/integration_verify_routes.py` 并在 `core/dashboard/server.py` 注册：`GET /api/integration-verify/specs/<name>/rounds`（轮次列表+进度）、`POST /api/integration-verify/specs/<name>/trigger`（done 追加，工位未安装时 200+未安装标志而非 5xx）、`POST /api/integration-verify/specs/<name>/rounds/<n>/stop`；沿既有 routes 鉴权惯例
- [x] 3.2 `core/dashboard/data/timeline.py` 新增 kind=`"integration-verify"` 节点输出（对齐 :159 admin 节点字段模式：time/kind/round/endpoint/trigger/elapsed/progress/status），同一 SPEC 多轮按时间并列，仅读轮次台账不阻塞主时间轴
- [x] 3.3 新建 `tests/test_dashboard_integration_verify.py`：rounds/trigger/stop API 语义、未安装降级 200+标志、时间轴节点字段与多轮并列、台账损坏容错、`integrating` 状态 SPEC 在既有数据面（timeline/spec 列表）读取不报错的回归断言

## 4. 前端观察面（UI 真相源 spec/changes/add-integration-verify/prototype/）

- [x] 4.1 `core/dashboard/static/src/pages/projects/components/SpecTimeline.tsx` 新增集成验证节点渲染：轮次号+状态 Tag+容器端点/时长/触发来源元信息行，活跃轮场景进度条与「点击节点查看 VNC 实况」提示，失败节点附失败于场景 N 注记；布局与组件选型对齐 prototype/ 锚 `iv-timeline`/`iv-node-integration-running`/`iv-node-integration-failed`，视觉遵循仓库根 `DESIGN.md`（theme.ts 单源 token、静态渲染禁动画、tabular-nums）
- [x] 4.2 新建 `core/dashboard/static/src/pages/projects/components/IntegrationVerifyModal.tsx`：meta 条（触发来源/容器/执行车道/时长）、VNC 实况入口卡（默认收起：状态点+端点+「弹出实况窗口」按钮，点击 window.open 经同源反代 `/api/playgroup/viewer/<endpoint>/` 弹独立窗口；失败轮=已冻结末帧+日志回放语义）、集成场景清单（时间戳+状态 Tag+失败原因注记）、操作日志区（playgroup JSONL 尾读等宽时间序、坏行跳过提示）、页脚（活跃轮 终止验证+查看完整 JSONL 日志；终态失败/被终止轮 重新发起集成验证+查看完整日志（SPEC 处于 `integrating` 时重发轮为 gate 轮，design D1））；结构对齐 prototype/ 锚 `iv-modal*`，弹窗由用户点击手势打开
- [x] 4.3 `core/dashboard/static/src/pages/projects/detail.tsx`：done SPEC 头部「触发集成验证」按钮（Popover 语义说明：新容器工位追加一轮/不影响既有 done 结论/容器用后即毁）+「集成验证（立项声明）」徽标（`.spec.yaml` 声明时显示）；未安装 playgroup 时点击给出未安装提示
- [x] 4.4 overview 面板移除：`core/dashboard/static/src/pages/overview/index.tsx` 删除 PlaygroupPanel 挂载、删除 `PlaygroupPanel.tsx` 文件；`core/dashboard/static/src/locales/zh-CN.ts` 与 `en-US.ts` 补齐集成验证词条并清理面板废弃词条
- [x] 4.5 `core/dashboard/static/src/pages/projects/listFilters.ts` `LIST_STATUSES` 增补 `'integrating'`、`core/dashboard/static/src/services/dashboard.ts` `STATUS_META` 增补同名键（两文件经 `satisfies Record<ListStatus,…>` 编译期键域锁定，MUST 同批增补、缺一 `npx max build` 即败）；locales 补 `services.status.integrating` 双语词条
- [x] 4.6 `core/dashboard/static` 下 `npx max build` 重建 dist 并确认产出包含集成验证弹窗 chunk、overview 无 playgroup chunk 残留

## 5. 文档与知识沉淀

- [x] 5.1 `docs/help/guides/05-verification.md` 新增集成验证章节（声明语义/自动追加/done 追加/判词与 done gate）；`docs/help/guides/08-dashboard.md` 移除 overview 工位面板段落、新增时间轴集成验证节点与弹窗观察说明（VNC 弹窗交互）；`docs/help/guides/21-playgroup-workstation.md` 新增集成验证容器消费语义（独占容器/用后即毁/并行上限）；`docs/help/reference/18-api-reference.md` 登记 integration-verify 三端点
- [x] 5.2 知识页更新：`spec/knowledge/domains/spec-lifecycle/spec-lifecycle-state-model.md`（integrating 状态与 gate）、`spec/knowledge/domains/verify-pipeline/verify-process-lifecycle.md`（机械验证后追加轮衔接）、`spec/knowledge/domains/workstation-integration/playgroup-panel.md`（面板移除与职责迁移）
