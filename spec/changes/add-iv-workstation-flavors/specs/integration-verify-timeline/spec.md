## MODIFIED Requirements

### Requirement: 时间轴集成验证节点
运行时间轴 MUST 为每个集成验证轮渲染独立节点：展示轮次号、状态 Tag（运行中/通过/失败/已终止）、容器端点、已运行时长与触发来源；活跃轮节点 MUST 展示场景进度条与「点击节点查看实况」提示；同一 SPEC 的多轮节点 MUST 按时间并列呈现。节点数据来自轮次记录轮询，未安装 playgroup 时节点仅呈现历史与 infra 失败记录，MUST NOT 产生报错占位。节点 meta MUST 展示该轮工位形态（`windows` →「Windows 桌面」、`windows-ssh` →「Windows SSH」、`linux-ssh` →「Linux SSH」、`android` →「Android」；旧台账无形态字段按 `windows`），活跃轮提示文案 MUST 按实况类型措辞——桌面 / Android 形态「点击节点查看实况」，终端形态「点击节点查看终端实况」，MUST NOT 对终端形态使用 VNC 专属措辞。

#### Scenario: 运行中节点可见且可点
- **WHEN** SPEC-A 集成验证轮 2 运行中（场景 2/5）
- **THEN** 时间轴出现「集成验证 · 第 2 轮」节点，带运行中 Tag、容器端点元信息行与 40% 进度条，点击打开弹窗

#### Scenario: 多轮并列
- **WHEN** SPEC 存在失败的第 1 轮与运行中的第 2 轮
- **THEN** 时间轴按时间顺序同时渲染两个集成验证节点，失败节点带失败 Tag 与失败于场景 N 的注记

#### Scenario: Linux 轮节点
- **WHEN** 轮次台账 `flavor` 为 `linux-ssh`
- **THEN** 节点 meta 显示「Linux SSH」，提示文案为「点击节点查看终端实况」，不出现 VNC 字样

### Requirement: 节点弹窗实况观察（VNC 默认收起、点击弹出）
弹窗 MUST 以紧凑入口卡呈现实况（默认收起，不内嵌大画面）：入口卡展示实况状态点、端点与「弹出实况窗口」按钮；点击后 MUST 经 dashboard 同源反向代理路径（`/api/playgroup/viewer/<endpoint>/`）在独立弹出窗口打开实况页面——`windows` / `android` 形态为 noVNC，`windows-ssh` / `linux-ssh` 形态为只读终端页（观察者键鼠 MUST NOT 进入工位）。实况页签标题、入口卡与弹出窗口标题 MUST 按端点 `viewer_kind` 取值（`vnc`：桌面实况 / Android 画面；`terminal`：终端实况），判定数据取 `/api/playgroup/summary` 端点白名单字段；noVNC 帧沿既有远端分辨率推导尺寸，终端帧 MUST NOT 依赖远端分辨率（按容器宽与既有兜底比例）。失败/终止轮入口卡呈现「已冻结 · 末帧与日志回放」语义，弹窗展示保留的末帧与操作记录回放；代理 MUST 只允许转发 registry 登记的 viewer 地址（防 SSRF）。

#### Scenario: 运行中轮弹出实况窗口
- **WHEN** 用户点击运行中轮弹窗内的「弹出实况窗口」
- **THEN** 独立窗口经同源反代加载该端点 noVNC 页面，桌面实况可见，弹窗主界面保持可操作

#### Scenario: 失败轮末帧回放
- **WHEN** 用户打开失败轮弹窗并点击实况入口
- **THEN** 弹出窗口展示该轮保留的末帧与操作日志回放，并标注「末帧回放」而非实时

#### Scenario: 非 registry 地址被拒绝
- **WHEN** 弹出窗口请求被篡改指向非 registry 登记地址
- **THEN** 反代返回 4xx 拒绝，不建立转发连接

#### Scenario: 终端轮实况页签
- **WHEN** 端点 `viewer_kind` 为 `terminal` 的轮次运行中，用户打开弹窗
- **THEN** 实况页签标题为「终端实况」，内嵌帧经同一 `ivViewerUrl` 地址加载只读终端页并显示 agent 执行的命令与输出，弹出窗口标题为「终端实况 · <端点>」

#### Scenario: Android 轮画面
- **WHEN** 端点 `flavor` 为 `android` 的轮次运行中，用户打开弹窗
- **THEN** 实况页签标题为「Android 画面」，内嵌帧经同源反代显示该工位 Android 画面

### Requirement: done SPEC 触发按钮与立项声明徽标
SPEC 详情页头部 MUST：done SPEC 显示「发起集成验证」按钮（带触发语义说明：新容器工位追加一轮、不影响既有 done 结论、容器用后即毁）；`.spec.yaml` 声明 `integration_verify: true` 的 SPEC 显示「集成验证（立项声明）」徽标及 `.spec.yaml` 元信息注记。playgroup 未安装时按钮点击 MUST 给出未安装提示而非静默失败。触发确认层（详情页头部「发起集成验证」与轮次弹窗页脚「重新发起集成验证」同款）MUST 提供「工位形态」选择：选项 = 当前可用形态（`windows` + `/api/playgroup/summary` 的 `capabilities` 中为真的 `windows_ssh` / `linux_ssh` / `android`，分别映射 `windows-ssh` / `linux-ssh` / `android`）；缺省选中配置 `iv.flavor`（经 `/api/config` 生效视图回显，非法/缺失归一为 `windows`；配置值不在可用选项内时回退 `windows`）；可用形态仅 `windows` 时 MUST NOT 渲染选择器（确认层视觉与请求形态均与变更前一致）；多形态确认层 MUST 以受控弹层承载选择器（不把 `Select` 嵌入 `Popconfirm`）；选择结果随触发请求提交；服务端返回 `flavor_unavailable` 时前端提示「该工位形态未就绪」且不发起轮次、无 5xx。

#### Scenario: done SPEC 头部触发入口
- **WHEN** 打开已 push SPEC 的详情页
- **THEN** 头部出现「发起集成验证」按钮，确认弹层说明追加轮语义

#### Scenario: 未安装时点击有反馈
- **WHEN** 在未安装 playgroup 的机器点击触发按钮
- **THEN** 前端提示「工位未安装」（探测语义与面板时代的未安装处理一致），不发起轮次、无 5xx

#### Scenario: 多形态选择器
- **WHEN** playgroup 上报 `linux_ssh` 能力且用户点击「发起集成验证」
- **THEN** 确认层出现「工位形态」选择（Windows 桌面 / Linux SSH），选择 Linux SSH 发起后触发请求携带 `flavor=linux-ssh`

#### Scenario: 单形态零视觉变化
- **WHEN** playgroup 仅 `windows` 可用
- **THEN** 确认层不出现形态选择器，触发请求不携带 `flavor`，界面与变更前一致

#### Scenario: 配置缺省形态选中
- **WHEN** 配置 `iv.flavor: linux-ssh` 且 `linux_ssh` 已就绪，用户打开触发确认层
- **THEN** 「工位形态」缺省选中「Linux SSH」，直接确认后触发请求携带 `flavor=linux-ssh`

#### Scenario: 形态未就绪反馈
- **WHEN** 触发请求返回 `{ok:false, flavor_unavailable:true}`
- **THEN** 前端提示「该工位形态未就绪」，不发起轮次

## ADDED Requirements

### Requirement: 轮次形态选择受理
`POST /api/integration-verify/specs/<name>/trigger?project=&flavor=<形态>` MUST 接受可选查询参数 `flavor`：缺省按配置 `iv.flavor`（再缺省 `windows`）；取值不在 `windows|windows-ssh|linux-ssh|android` 内 MUST 返回 400；形态未就绪（`capabilities` 未上报为真）MUST 受理为 200 + `{ok:false, flavor_unavailable:true, flavor:<形态>}` 且不写触发信号；受理成功时单槽信号文件 MUST 携带 `flavor` 字段供车道消费；不带 `flavor` 的请求行为 MUST 与变更前一致。

#### Scenario: 缺省行为零变化
- **WHEN** 不带 `flavor` 调用 trigger
- **THEN** 受理语义与响应体与变更前一致，信号文件 `flavor` 字段取配置缺省值

#### Scenario: 非法形态
- **WHEN** 以 `flavor=macos` 调用 trigger
- **THEN** 返回 400，不写信号文件

#### Scenario: 形态未就绪
- **WHEN** 以 `flavor=android` 调用 trigger 而 `capabilities.android` 不为真
- **THEN** 返回 200 + `{ok:false, flavor_unavailable:true, flavor:"android"}`，不写信号文件

#### Scenario: 信号携带形态
- **WHEN** 以 `flavor=linux-ssh` 调用 trigger 且形态就绪
- **THEN** 受理成功，信号文件含 `"flavor": "linux-ssh"`，车道以其建轮
