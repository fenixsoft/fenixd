# UI 真相源：集成验证弹窗与时间轴节点

- 原型层级：vendor（React 19.2.7 + antd 6.6.0 真组件渲染，主题 token 取自 core/dashboard/static/src/theme.ts 单源，遵守 DESIGN.md 设计宪法）。
- 状态：用户已批准（round 1 批注一条：VNC 实况默认收起、点击弹出独立窗口；已修订入 index.html；用户指示不再二次确认直接立项）。
- 入口页 index.html：SPEC 详情页时间轴形态（立项 / 实现 Agent 记录 / 机械验证 / 集成验证第 1 轮失败 / 第 2 轮运行中）、done SPEC 页头「触发集成验证」按钮与立项声明徽标。
- 运行中弹窗 / 失败轮次弹窗截图见 round2-modal-running.png / round1-modal-failed.png（VNC 已按批注改为紧凑入口卡）。
- 数据全部为内联假数据（SPEC 名 add-weekly-report 为虚构示例）。
- 稳定锚：iv-spec-header、iv-spec-badges、iv-trigger-verify、iv-timeline、iv-node-integration-failed、iv-node-integration-running、iv-modal、iv-modal-meta、iv-modal-vnc、iv-modal-scenarios、iv-modal-logs、iv-modal-footer。
- 本地伺服：python3 .fenix/bin/proto_serve.py（对外评审地址按用户级约定换 http://home.icyfenix.cn:8787）。

## Revision 2（2026-12-05，用户批注）

「vnc实况默认是展开的，改为点击可以弹出窗口」被用户本人收回：运行轮的 VNC 改回**默认嵌入展开**（弹窗打开节点即见 Windows 桌面实时操作，iv-modal-vnc 为 16:9 嵌入画面），「弹出独立窗口」降为辅助按钮；终态轮保持冻结卡（日志回放）。实现按本原型执行（IntegrationVerifyModal.tsx 同步修订）。

## Revision 3（2026-12-06，用户指令 m02998 直接确认）

「VNC界面应该嵌入在运行时间轴中，不是显示在界面最上方」——实现形态对齐时间轴
run 节点「查看运行记录」的内嵌 Collapse：iv 节点折叠头「查看集成验证过程」+
右侧全屏按钮（完整弹窗降级为副入口），面板默认展开（defaultActiveKey），
运行轮内嵌 noVNC iframe（endpoint 取时间轴 item 归并值，零请求，15s 自愈刷新），
终态轮显示已冻结卡。锚 iv-timeline / iv-node-integration-* 的「点击开弹窗」
交互语义自本版起由「点击展开内嵌面板」取代；弹窗锚（iv-modal-*）保留为
全屏视图语义。实证截图：.history/iv-round24-inline-vnc-tile.png（Round 24
运行中，时间轴节点内实时 Windows 桌面，提交 198334797）。
