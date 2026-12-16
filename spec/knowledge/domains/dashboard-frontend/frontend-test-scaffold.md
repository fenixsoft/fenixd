# dashboard 前端守卫测试脚手架与实页验证手法

<!-- knowledge: capability=frontend-test-scaffold rev=1
     sources=spec/knowledge/_inbox/done/iv-vnc-frame-fit-and-current-scenario.md -->

dashboard 前端（`core/dashboard/static/`）的守卫测试基建与无后端实页验证手法：组件级测试在 Node 无 jsdom 环境跑通、纯函数直测的导入纪律，以及不触发真实业务轮次就能在活页上验证渲染面。

## 规则

- 组件级守卫测试走共用 SSR 脚手架 `tests/fixtures/ssrBundle.mjs`：经 esbuild 把入口 tsx（连同依赖链）打包为临时 ESM，用 react-dom/server 渲染后断言 DOM，无需 jsdom。react / react-dom / antd / dayjs / @ant-design/icons / react-markdown / remark-gfm 保持 external（由测试进程的 node_modules 解析）；`services/dashboard` 与 `@umijs/max` 以桩模块顶替（SSR 不跑 effect，桩只为模块链完整），构建期生成的 css 以空模块顶替。桩的具名导出按页面依赖链补齐——缺导出让打包当场失败，不静默漏测。先例 `specTimelineChainNodes.test.mjs` 保持自包含不回改，其后新增的组件测试一律复用本脚手架。
- 纯函数直测不经 esbuild：不被组件依赖链打包的纯函数 `.ts` 由 Node 类型擦除直接 import，import 路径必须带 `.ts` 扩展名（省略扩展名在 Node ESM 下解析失败）。
- 实页验证不触发真实业务轮次的手法：Playwright `page.route` 拦截 `/api/specs/<spec>?project=…` 的响应，往 `timeline` 里注入目标节点（如 running 的 integration-verify 节点，`endpoint` 指向活着的 viewer）——真实页面代码照常渲染被测分支；只在浏览器内改写响应，不落任何服务端状态。适用于依赖 daemon/工位侧状态才出现的 UI 形态。
- 临时验证脚本放 `.history/`（gitignore 面），不入库。

## 代码锚点

- 共用脚手架：`core/dashboard/static/tests/fixtures/ssrBundle.mjs`（esbuild 打包 + SSR 装载 + services/umi 桩）
- 消费方：`core/dashboard/static/tests/vncFrameFit.test.mjs`、`core/dashboard/static/tests/ivNodeActivityAndTriggerLabel.test.mjs`（脚手架复用 + 纯函数 `.ts` 直测）；`core/dashboard/static/tests/specTimelineChainNodes.test.mjs`（脚手架抽出先例，自包含）
- 运行方式：`cd core/dashboard/static && node --test tests/<name>.test.mjs`

## 溯源

- 2026-12-16 iv-vnc-frame-fit-and-current-scenario（spec/knowledge/_inbox/done/iv-vnc-frame-fit-and-current-scenario.md） — 新建本页：折叠共用 SSR 测试脚手架契约（external 清单、桩补齐纪律、先例不回改）、纯函数 `.ts` 带扩展名直测导入、Playwright 路由拦截注入时间轴节点的无轮次实页验证手法
