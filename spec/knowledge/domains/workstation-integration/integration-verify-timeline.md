# 集成验证观察面（时间轴节点与轮次弹窗）

<!-- knowledge: capability=integration-verify-timeline rev=3
     sources=spec/changes/add-integration-verify,spec/changes/add-iv-workstation-flavors,spec/knowledge/_inbox/done/iv-vnc-frame-fit-and-current-scenario.md -->

SPEC 详情页对集成验证轮的观察面：运行时间轴节点（含进行中轮的内嵌实况面板与当前执行事项）、轮次弹窗（实况页签 / 场景清单 / 日志尾读 / 页脚操作）、done SPEC「发起集成验证」按钮与立项声明徽标。UI 真相源为 add-integration-verify 的 vendor 原型（用户已批准），数值与阈值以 SPEC Scenario 为准。

## 规则

- 时间轴节点：每轮独立节点 kind=`integration-verify`，展示轮次号、状态 Tag（运行中/通过/失败/已终止）、容器端点、工位形态（`windows`→Windows 桌面、`windows-ssh`→Windows SSH、`linux-ssh`→Linux SSH、`android`→Android；旧台账缺字段按 `windows`）、已运行时长与触发来源；节点携带 `phase` 字段——集成验证阶段只有三段 `queued → creating → agent`（`integration_verify._mark_phase`），场景执行发生在 agent 阶段。前端时间轴节点类型是单个对象类型（`kind` 为联合值字段，非可辨识联合），`phase` 为节点字段之一。活跃轮带进度块：进度条占满节点宽，进度行带当前执行事项——「场景进度 x/y · 当前：<场景名>」（拼装单源 `utils/ivProgress.ts` 的 `ivProgressLine`；`creating` 阶段显示创建中文案、全部场景已出判词显示收尾中）。同一 SPEC 多轮按时间并列；失败节点附「失败于场景 N」注记（读台账判词）；进行中（排队/运行）节点默认展开内嵌实况面板、已结束轮默认收起。数据仅读轮次台账，不阻塞主时间轴；playgroup 未安装时只呈现历史与 infra 失败记录，不产生报错占位。
- 节点内嵌实况面板（`IntegrationVerifyInline`）：实况态（轮进行中、容器就绪、有端点）不画边框，VNC 帧顶格铺开；创建中 / 冻结态仍是带边框提示框。桌面 / Android 画面帧纯观察（不吃指针事件）；轮次中途死亡时已加载帧静默冻结，提供刷新按钮重建加载。
- 节点弹窗：meta 条（触发来源/容器端点/工位形态/执行车道/时长）+ 页签（「桌面实况」实况区 ｜「Agent 过程」运行记录控件）+ 场景清单 + 操作日志区。实况区在实况态直接内嵌实况帧，帧下方状态点 + 端点 + 「弹出实况窗口」按钮——弹出窗口由用户点击手势触发（防浏览器拦截，被拦截时提示手动允许），弹窗主界面保持可操作。实况类型由 `/api/playgroup/summary` 端点白名单字段 `viewer_kind` 单点判定：`vnc` 为 noVNC（`windows`→桌面实况、`android`→Android 画面），`terminal` 为只读终端实况（`windows-ssh` / `linux-ssh`，观察者键鼠不进入工位）；端点无 viewer（`viewer_kind: null`）时不提供实况入口。终端帧不依赖远端分辨率，按容器宽与既有兜底比例渲染。页签标题、实况区与弹出窗口标题按 `viewer_kind` + 轮次 `flavor` 取 i18n 键（映射纯函数 `utils/ivViewerKind.ts`），终端形态不含 VNC 字样。
- 实况帧承载与尺寸：时间轴节点内嵌面板与弹窗实况区的实况帧统一由 `VncLiveFrame` 组件承载，页面不各自手写 iframe；地址一律经嵌入态感知单源 `ivViewerUrl`。桌面 / Android 帧尺寸按远端桌面分辨率等比推导（纯函数 `utils/vncFrame.ts` 的 `fitVncFrame(容器宽, 高封顶, 桌面分辨率)`：高 = min(封顶, 容器宽/桌面比例)，宽 = 高×比例）——不用 `width:100% + aspect-ratio + max-height` 三者并存的形态，高度封顶后宽度仍占满会把帧拉宽、noVNC 等比缩放居中后两侧露黑边；高封顶生效时帧窄于容器，作为块级元素自然左对齐。远端分辨率取法：viewer 与 dashboard 同源，帧加载后每 500ms 读 iframe 文档里**面积最大**的 `<canvas>` 的 `width/height`（帧缓冲分辨率；noVNC 视口缩放只改 CSS 尺寸不动它；必须取最大者——noVNC 另有一枚鼠标光标小 canvas）；读不到（未出画/反代错误体/跨源）按 16:9 兜底，分辨率未测得前回落 16:9 CSS 形态。
- 当前执行事项数据面：时间轴节点的 `current_scenario` 由后端 `core/dashboard/data/timeline.py` 的 `_iv_current_scenario` 推导——轮次进行中且 `phase == "agent"` 时取按声明序首个尚无判词的场景名；创建中/排队、全部场景已出判词（收尾中）、终态轮不下发该字段。场景序号归一复用 `integration_verify._receipt_key`（声明场景 `id` 与判词 `scenario` 同口径比较，畸形值不参与匹配），不得本地另写归一。
- 冻结语义：失败/被终止轮实况区呈「已冻结 · 末帧与日志回放」，弹出窗口展示该轮保留末帧与操作记录回放并标注「末帧回放」而非实时。
- 弹窗并列区：集成场景清单每场景带时间戳与状态 Tag（通过/运行中/待执行/失败，失败附原因注记）；操作日志区为 playgroup JSONL 尾读（等宽字体、时间序，坏行跳过并提示计数），随轮询增量刷新、无整页刷新。
- 页脚操作：活跃轮 =「终止验证」（危险按钮，确认后经单槽信号受理，daemon 侧落地 stopped 与容器销毁）+「查看完整 JSONL 日志」；终态失败/被终止轮 =「重新发起集成验证」（等价手动触发一次性轮；SPEC 处于 `integrating` 时重发轮为 gate 轮）+查看日志。done SPEC 的弹窗不出现任何会改变 done 状态的操作。
- 详情页头部：done SPEC 无条件渲染「发起集成验证」按钮（Popover 说明追加轮语义：新容器工位追加一轮、不影响既有 done 结论、容器用后即毁）；`.spec.yaml` 声明 SPEC 显示「集成验证（立项声明）」徽标；playgroup 未安装时点击给出「工位未安装」提示而非静默失败、无 5xx。触发确认层（详情页头部与弹窗页脚「重新发起」同款）提供「工位形态」选择：选项 = 当前可用形态（`windows` + summary `capabilities` 中为真的 `windows_ssh` / `linux_ssh` / `android`，映射为 `windows-ssh` / `linux-ssh` / `android`），缺省选中配置 `iv.flavor`（非法/越界回退 `windows`）；可用形态仅 `windows` 时不渲染选择器（视觉与请求逐字节不变）；多形态以受控弹层承载 Select（不把 Select 嵌入 Popconfirm）；选择随触发请求 `flavor` 提交；响应 `flavor_unavailable` 时提示「该工位形态未就绪」且不发起轮次。
- 状态键域：`integrating` 同批进 `LIST_STATUSES` 与 `STATUS_META`（`satisfies Record<ListStatus,…>` 编译期键域锁定，两文件缺一即构建失败），状态文案走 `services.status.integrating` 双语词条；新增 UI 词条在 zh-CN / en-US 成对登记，无硬编码直出。
- API 三端点（沿既有 routes 鉴权惯例）：`GET /api/integration-verify/specs/<name>/rounds`（轮次列表+进度；无台账 spec 返回 200 空载荷）、`POST .../trigger?flavor=<形态>`（done 追加受理：spec 不存在 404、状态受理域外 403、daemon 未运行/未托管 409 前置拦截、单槽信号冲突 409、工位未安装 200+未安装标志；可选 `flavor` 非法 400、形态未就绪 200+`flavor_unavailable` 不写信号，受理成功信号携带 `flavor`，缺省取配置 `iv.flavor`→`windows`）、`POST .../rounds/<n>/stop`（缺轮 404、终态轮 200+`ok:false` 幂等拒绝、活跃轮受理 200、单槽冲突 409）。
- 接口兼容：`/api/playgroup/summary`、`/api/playgroup/logs/<endpoint>` 与 viewer 同源反代为本能力与集成验证车道的既有消费面（契约语义见 `playgroup-panel`），viewer SSRF 白名单随行——非 registry 登记地址一律 4xx 拒绝、不建立转发连接。
- overview 零残留：overview 页不含任何 playgroup 区块（含空态占位），统计卡与项目清单布局不受影响。

## 代码锚点

- 时间轴节点数据面：`core/dashboard/data/timeline.py`（kind=integration-verify 节点，字段 time/kind/round/endpoint/trigger/elapsed/progress/status/phase/current_scenario，经 `/api/specs/<name>` 输出；`_iv_current_scenario` 推导当前执行事项）
- 实况帧承载：`core/dashboard/static/src/pages/projects/components/VncLiveFrame.tsx`；尺寸推导单源 `core/dashboard/static/src/utils/vncFrame.ts`；进度行拼装单源 `core/dashboard/static/src/utils/ivProgress.ts`
- 节点渲染与内嵌实况面板：`core/dashboard/static/src/pages/projects/components/SpecTimeline.tsx`、`core/dashboard/static/src/pages/projects/components/IntegrationVerifyInline.tsx`
- 弹窗组件：`core/dashboard/static/src/pages/projects/components/IntegrationVerifyModal.tsx`
- 头部按钮/徽标：`core/dashboard/static/src/pages/projects/detail.tsx`
- 状态键域锁定：`core/dashboard/static/src/pages/projects/listFilters.ts`、`core/dashboard/static/src/services/dashboard.ts`
- API 路由：`core/dashboard/routes/integration_verify_routes.py`（server.py 注册挂载）
- 守卫测试：`tests/test_dashboard_integration_verify.py`（rounds/trigger/stop API 语义、未安装降级 200、时间轴节点字段与多轮并列、活跃节点 current_scenario、台账损坏容错、integrating 数据面回归）；`core/dashboard/static/tests/vncFrameFit.test.mjs`、`core/dashboard/static/tests/ivNodeActivityAndTriggerLabel.test.mjs`（帧尺寸推导与进度行/按钮文案，Node 侧直跑）

## 溯源

- 2026-12-04 add-integration-verify（spec/changes/add-integration-verify/） — 新建本页：时间轴集成验证节点、轮次弹窗（VNC 默认收起/场景清单/JSONL 尾读/页脚操作）、done 触发按钮与立项声明徽标、integration-verify 三端点、/api/playgroup/* 接口兼容承接与 overview 面板移除零残留
- 2026-12-14 add-iv-workstation-flavors（spec/changes/add-iv-workstation-flavors/） — 节点展示工位形态、按实况类型措辞（终端去 VNC 专属文案）、弹窗三类实况（桌面 / Android 画面 / 只读终端）按 viewer_kind 单点驱动、确认层工位形态选择（单形态零变化）、trigger 可选 flavor 与 flavor_unavailable 受理
- 2026-12-16 iv-vnc-frame-fit-and-current-scenario（spec/knowledge/_inbox/done/iv-vnc-frame-fit-and-current-scenario.md） — 折叠实况帧统一承载与定尺寸（VncLiveFrame/fitVncFrame 按桌面分辨率等比、canvas 最大面积读取与 16:9 兜底）、实况态无边框内嵌面板与弹窗实况区直接内嵌帧（覆盖入口卡默认收起）、时间轴当前事项（current_scenario 推导与 ivProgressLine 进度行、进度条占满节点宽）、phase 三段字段下发、done 按钮「触发集成验证」改名「发起集成验证」
