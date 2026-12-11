# 注入式批注器与宿主页弹窗 focus trap（fenix-ui-debug / fenix-prototype）

## 背景

fenix-ui-debug 对 dashboard SPEC 页做界面批注（会话 `dashboard-spec-detail`，
2026-12-11）：集成验证「打开完整视图」弹窗（antd 6 Modal）打开后，右下角批注
面板的 textarea 无法输入——点进去光标立刻丢失，按键不进面板。

## 结论

- antd 6（`@rc-component/dialog` 1.10，Panel.js）在 Modal/Drawer 可见时启用
  focus trap：`@rc-component/util` 的 `useLockFocus` → `lockFocus`，在
  **window 冒泡阶段**监听 `focusin`；只要 `document.activeElement` 不在弹窗
  面板内，就聚焦弹窗内首个可聚焦元素（`tabIndex=-1` 的面板容器不可聚焦，
  首个即关闭按钮 `.ant-modal-close`）。
- 注入式批注器（`skills/fenix-prototype/assets/annotator.js`，fenix-ui-debug
  与 fenix-prototype 共用同一资产）带**焦点护栏**：在 `window` **捕获阶段**
  监听 `focusin` / `focusout`，target 在面板内（shadow 形态即 `#fpa-root`
  host 元素），或 `focusout` 的 `relatedTarget`（即将获得焦点的元素）在面板
  内，一律 `stopImmediatePropagation()`。效果：页面监听（含 trap）对批注面板
  的焦点事件不可见，弹窗打开期间面板可正常输入；页面自身元素之间的焦点事件
  不受影响，页面 trap 对面板外的页面元素照常生效。
- 只截面板自己的 `focusin` 不够：焦点从弹窗元素移入面板时，弹窗自己的
  `focusout`（`relatedTarget` = 面板）若被页面看到，「focusout 后延时复查
  activeElement」型 trap（react-focus-lock 形态）仍会在下一拍把焦点夺回。
- 护栏放在 window 捕获阶段的原因：事件派发顺序是 window 捕获 → document
  捕获 → … → target → … → document 冒泡 → window 冒泡。在 window 捕获先手
  截断，可同时拦住冒泡型（antd）与捕获型（Radix FocusScope：document 捕获）
  trap；面板边界上的冒泡拦截拦不住捕获型。
- 已知边界：(1) window 捕获阶段且**先于**批注器注册的监听截不住（同节点同
  阶段按注册顺序触发；弹窗 trap 都在弹窗打开时才注册，晚于注入脚本）；
  (2) 原生 `<dialog>.showModal()` 令弹窗外元素 inert，属浏览器机制而非事件
  拦截，不在护栏范围。
- Chromium 行为备注：`element.blur()`（焦点落到 body）**不派发** blur /
  focusout，不能用它验证 trap 是否生效；要让焦点移到另一个可聚焦元素。
- Playwright 取证备注：对 hash 路由页 `page.goto` 到同一 URL 是同文档导航，
  SPA 状态（已打开的弹窗）会跨脚本残留，取证前先 `goto('about:blank')` 或
  `reload`。antd v6 没有 `.ant-modal-content`（语义键已改名 `container`）。

## 证据

- 修复前复现（真实 dashboard 页 + antd Modal）：点面板 textarea 后
  `document.activeElement` = `BUTTON.ant-modal-close`，键入 hello 后 textarea
  仍为空。
- 修复后同页：`document.activeElement` = `#fpa-root`，textarea 收到
  「弹注测试hello」；焦点移到弹窗外的页面元素（时间轴 tab）仍被 antd 立即
  拉回 `.ant-modal-close`。
- 回归测试：`tests/test_annotator_focus_guard.py`（Chromium 实跑；bubble /
  capture / early / delayed 四种 trap 形态 + attachShadow 不可用的光 DOM 降级
  + 「页面 trap 对非面板元素仍生效」对照；Playwright / Chromium 缺失即
  skip）。修复前 5 失败 4 通过，修复后 9 通过。
- 库源码：`core/dashboard/static/node_modules/@rc-component/dialog/es/Dialog/
  Content/Panel.js`（`useLockFocus` 调用点）、`@rc-component/util/es/Dom/
  focus.js`（`lockFocus` / `syncFocus`）。
- 同会话批注回收出的 dashboard 集成验证界面问题（触发按钮移到时间轴
  右下角、已结束轮默认收起、弹窗移除操作日志面板、场景行换行）按用户指令
  原地修复，未立 SPEC；回归测试在
  `core/dashboard/static/tests/ivTimelineTriggerAndCollapse.test.mjs` 与
  `ivModalScenarioList.test.mjs`。
