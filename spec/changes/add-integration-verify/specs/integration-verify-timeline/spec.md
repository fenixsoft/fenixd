# integration-verify-timeline — 集成验证时间轴节点与实况弹窗

运行时间轴上的集成验证观察面：节点形态、节点弹窗（VNC 实况入口卡 / 场景清单 / 日志尾读 / 页脚操作）、done SPEC 触发按钮与立项声明徽标。UI 真相源：`spec/changes/add-integration-verify/prototype/`（vendor 级原型，用户已批准）；UI 宪法：仓库根 `DESIGN.md`；界面布局与组件选型以 prototype/ 为准，数值与阈值以本规格 Scenario 为准。

## ADDED Requirements

### Requirement: 时间轴集成验证节点
运行时间轴 MUST 为每个集成验证轮渲染独立节点：展示轮次号、状态 Tag（运行中/通过/失败/已终止）、容器端点、已运行时长与触发来源；活跃轮节点 MUST 展示场景进度条与「点击节点查看 VNC 实况」提示；同一 SPEC 的多轮节点按时间并列呈现。节点数据来自轮次记录轮询，未安装 playgroup 时节点仅呈现历史与 infra 失败记录，MUST NOT 产生报错占位。

#### Scenario: 运行中节点可见且可点
- **WHEN** SPEC-A 集成验证轮 2 运行中（场景 2/5）
- **THEN** 时间轴出现「集成验证 · 第 2 轮」节点，带运行中 Tag、容器端点元信息行与 40% 进度条，点击打开弹窗

#### Scenario: 多轮并列
- **WHEN** SPEC 存在失败的第 1 轮与运行中的第 2 轮
- **THEN** 时间轴按时间顺序同时渲染两个集成验证节点，失败节点带失败 Tag 与失败于场景 N 的注记

### Requirement: 节点弹窗实况观察（VNC 默认收起、点击弹出）
弹窗 MUST 以紧凑入口卡呈现 VNC 实况（默认收起，不内嵌大画面）：入口卡展示实况状态点、端点与「弹出实况窗口」按钮；点击后 MUST 经 dashboard 同源反向代理路径（`/api/playgroup/viewer/<endpoint>/`）在独立弹出窗口打开 noVNC 实况。失败/终止轮入口卡呈现「已冻结 · 末帧与日志回放」语义，弹窗展示保留的末帧与操作记录回放；代理 MUST 只允许转发 registry 登记的 viewer 地址（防 SSRF）。

#### Scenario: 运行中轮弹出实况窗口
- **WHEN** 用户点击运行中轮弹窗内的「弹出实况窗口」
- **THEN** 独立窗口经同源反代加载该端点 noVNC 页面，桌面实况可见，弹窗主界面保持可操作

#### Scenario: 失败轮末帧回放
- **WHEN** 用户打开失败轮弹窗并点击实况入口
- **THEN** 弹出窗口展示该轮保留的末帧与操作日志回放，并标注「末帧回放」而非实时

#### Scenario: 非 registry 地址被拒绝
- **WHEN** 弹出窗口请求被篡改指向非 registry 登记地址
- **THEN** 反代返回 4xx 拒绝，不建立转发连接

### Requirement: 弹窗场景清单与操作日志
弹窗 MUST 并列呈现：集成场景清单（Agent 车道逐项执行，每场景带时间戳与状态 Tag：通过/运行中/待执行/失败，失败场景附失败原因注记）与操作日志区（playgroup JSONL 尾读，等宽字体、时间序，坏行跳过并提示计数）。

#### Scenario: 场景与日志同屏刷新
- **WHEN** 轮次运行中场景 2 判 pass 且 agent 开始场景 3
- **THEN** 弹窗内场景清单状态与 JSONL 日志区随轮询刷新，无整页刷新

### Requirement: 弹窗页脚操作
弹窗页脚 MUST 提供：活跃轮「终止验证」（危险按钮，确认后轮次 stopped、容器销毁）与「查看完整 JSONL 日志」（跳转完整日志视图）；终态失败/被终止轮「重新发起集成验证」（等价于手动触发一次性轮；立项声明 SPEC 处于 `integrating` 时重发轮为 gate 轮——passed 才放行 done）。done SPEC 追加轮的弹窗 MUST NOT 出现任何会改变 SPEC done 状态的操作。

#### Scenario: 终止与重发起入口齐备
- **WHEN** 分别打开运行中轮与失败轮弹窗
- **THEN** 运行中轮页脚为「终止验证 + 查看完整 JSONL 日志」，失败轮页脚为「重新发起集成验证 + 查看完整 JSONL 日志」

### Requirement: done SPEC 触发按钮与立项声明徽标
SPEC 详情页头部 MUST：done SPEC 显示「触发集成验证」按钮（带触发语义说明：新容器工位追加一轮、不影响既有 done 结论、容器用后即毁）；`.spec.yaml` 声明 `integration_verify: true` 的 SPEC 显示「集成验证（立项声明）」徽标及 `.spec.yaml` 元信息注记。playgroup 未安装时按钮点击 MUST 给出未安装提示而非静默失败。

#### Scenario: done SPEC 头部触发入口
- **WHEN** 打开已 push SPEC 的详情页
- **THEN** 头部出现「触发集成验证」按钮，确认弹层说明追加轮语义

#### Scenario: 未安装时点击有反馈
- **WHEN** 在未安装 playgroup 的机器点击触发按钮
- **THEN** 前端提示「工位未安装」（探测语义与面板时代的未安装处理一致），不发起轮次、无 5xx

### Requirement: overview 面板移除后的路由与接口兼容
集成验证观察面迁移后，`/api/playgroup/summary`、`/api/playgroup/logs/<endpoint>` 与 viewer 反代路由 MUST 保留（供车道与弹窗消费）；overview 页 MUST NOT 再渲染任何 playgroup 区块（含空态占位）。

#### Scenario: overview 页无 playgroup 痕迹
- **WHEN** 打开 overview 页（playgroup 已安装）
- **THEN** 页面无工位面板、无残留空态，统计卡与项目清单布局不受影响
