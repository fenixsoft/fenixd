# 集成验证 VNC 内嵌帧按桌面分辨率定尺寸 + 时间轴节点当前事项

## 背景

2026-12-14 用户对 SPEC 详情页运行时间轴的三条指令：VNC 窗口不要边框和左右
黑边、按桌面大小显示宽度并左对齐；进行中的事项显示在进度条处、进度条占满；
「触发集成验证」按钮改名「发起集成验证」。原地修复，不立 SPEC。

## 结论

- 时间轴节点内嵌面板与弹窗 VNC 入口卡的实况帧统一由 `VncLiveFrame`
  （`core/dashboard/static/src/pages/projects/components/VncLiveFrame.tsx`）
  承载，页面不再各自手写 iframe；地址仍走 `ivViewerUrl` 单源（嵌入态感知）。
  内嵌面板只在实况态（进行中、容器就绪、有端点）不画边框，创建中 / 冻结态
  仍是带边框提示框。
- 帧尺寸由 `@/utils/vncFrame` 的 `fitVncFrame(容器宽, 高封顶, 桌面分辨率)`
  纯函数推导：高 = min(封顶, 容器宽 / 桌面比例)，宽 = 高 × 比例。此前的形态
  是 `width:100% + aspect-ratio:16/9 + max-height` 三者并存——高度封顶后
  宽度仍占满，帧被拉成约 3.5:1，noVNC 把桌面等比缩放后居中，两侧露出黑边。
- 远端桌面分辨率的取法：viewer 与 dashboard 同源，帧加载后每 500ms 读
  iframe 文档里**面积最大**的 `<canvas>` 的 `width/height`（= 帧缓冲分辨率；
  noVNC 的视口缩放只改 CSS 尺寸、不动它）。必须取最大者——noVNC 另有一枚
  鼠标光标小 canvas。读不到（未出画 / 反代错误体 / 跨源）按 16:9 兜底。
- 实测 `probe-session` viewer（桌面 1280×800）：容器宽 1478 → 帧 672×420、
  贴左，canvas 的 CSS 尺寸正好铺满帧；容器宽 340 → 帧 340×212.5。
- 时间轴节点的 `current_scenario` 由后端
  `core/dashboard/data/timeline.py` 的 `_iv_current_scenario` 推导：轮次进行中
  且 `phase == "agent"` 时取按声明序首个尚无判词的场景名；创建中 / 排队、
  全部场景已出判词（收尾中）、终态轮不下发。场景序号归一复用
  `integration_verify._receipt_key`（声明场景 `id` 与判词 `scenario` 同口径
  比较）。前端进度行文案单源 `@/utils/ivProgress` 的 `ivProgressLine`。
- 集成验证阶段只有三段：`queued → creating → agent`
  （`integration_verify._mark_phase`），场景执行发生在 agent 阶段。
- `SpecDetail['timeline']` 节点类型此前漏声明 `phase`（后端一直在下发），
  已补；时间轴节点类型是单个对象类型（`kind` 是联合值），不是可辨识联合。
- 部署面：前端 `npm run build` 后 dashboard 按请求现读 dist，即时生效；后端
  Python 改动必须 `systemctl restart fenix-dashboard.service`，并核对
  `systemctl show -p ActiveEnterTimestamp fenix-dashboard.service` 晚于代码
  mtime（否则线上 API 实测结果不代表工作树代码）。
- 不触发真实轮次验证 VNC 的方法：Playwright `page.route` 拦截
  `/api/specs/<spec>?project=…` 的响应，往 `timeline` 里注入一个 running 的
  integration-verify 节点（`endpoint` 指向活着的 viewer，如 registry 里的
  `probe-session`），真实页面代码照常渲染；只在浏览器内改写，不落服务端状态。

## 证据

- 测试：`core/dashboard/static/tests/vncFrameFit.test.mjs`（8）、
  `ivNodeActivityAndTriggerLabel.test.mjs`（7）、
  `tests/test_dashboard_integration_verify.py::TestTimelineNodes::test_active_node_carries_current_scenario`。
- 共用测试脚手架：`core/dashboard/static/tests/fixtures/ssrBundle.mjs`
  （esbuild 打包 + react-dom/server SSR，抽自 specTimelineChainNodes.test.mjs；
  直接 import 的纯函数 `.ts` 走 Node 类型擦除，路径须带 `.ts` 扩展名）。
- 实页验证（临时脚本在 `.history/uidebug/`，不入库）：进度条宽 = 节点宽；
  进度行「场景进度 0/2 · 当前：交付物冒烟: agents/code-fix.md」；面板与帧
  无边框；帧 672×420 左对齐、canvas 铺满帧；页面无报错。
