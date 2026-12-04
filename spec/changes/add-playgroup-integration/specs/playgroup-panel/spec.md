# Playgroup Panel — dashboard 工位集成条件模块

对外可见的 playgroup 工位集成面：探测、状态卡、viewer 实况、操作日志时间线，以及"未安装即隐身"的解耦边界。设计真相源：`docs/plans/2026-12-02-fenixd-playgroup.md` §8/§9；UI 宪法：仓库根 `DESIGN.md`。

## ADDED Requirements

### Requirement: 探测语义（registry + describe 双面）
系统 SHALL 通过双面探测判定 playgroup 可用性：(a) `~/.fenix-playgroup/registry.json` 存在且可解析；(b) `playgroup describe --json` 在超时窗口内返回 `installed:true`。两面同时命中才视为已安装。探测结果 SHALL 按 TTL 缓存，且探测失败 MUST NOT 产生告警、重试风暴或 daemon 级后台任务。

#### Scenario: registry 缺失时整块隐藏
- **WHEN** `~/.fenix-playgroup/registry.json` 不存在或不可解析
- **THEN** playgroup 相关 API 返回"未安装"语义（HTTP 200 + 空数据标志，非 5xx），dashboard 页面不渲染任何 playgroup 区块

#### Scenario: describe 超时按未安装处理
- **WHEN** `playgroup describe --json` 子进程超过超时窗口（5s）未返回
- **THEN** 系统按"未安装"语义处理（与 registry 缺失一致），不崩溃、不重试风暴

#### Scenario: installed:false 与未安装同语义
- **WHEN** describe 返回 `installed:false`
- **THEN** 面板整块隐藏，与 registry 缺失时行为一致

### Requirement: 工位状态卡
面板 SHALL 为 describe 返回的每个 endpoint 渲染状态卡，展示端点名称、形态（container/physical）、健康状态（healthy/unreachable）与 viewer 端口信息；unreachable 端点 MUST 以降级样式呈现且不阻塞其他端点渲染。

#### Scenario: 多端点状态并列呈现
- **WHEN** describe 返回 healthy 的 win11 与 unreachable 的 img-verify 两个端点
- **THEN** 面板同时渲染两张状态卡，win11 正常样式、img-verify 降级样式标注不可达原因

### Requirement: viewer 实况（同源反代 iframe）
对 healthy 且带 viewer 端口的 endpoint，面板 SHALL 通过 dashboard 同源反向代理路径（`/api/playgroup/viewer/<endpoint>/`）嵌入 8006 系 viewer 实况 iframe；代理 SHALL 只允许转发到 registry 登记的 viewer 地址（防 SSRF）。若 websocket 透传在实现中不可行，MAY 回退为 iframe 直连 viewer URL，并将远程访问的 frp 透传注记写入 docs。

#### Scenario: healthy 端点可看实况
- **WHEN** win11 端点 healthy 且 viewer 端口 8007 存活
- **THEN** 状态卡内嵌 iframe，经同源反代路径加载 viewer 页面，桌面实况可见

#### Scenario: 非 registry 地址被代理拒绝
- **WHEN** 代理收到指向非 registry 登记 viewer 地址的转发请求
- **THEN** 返回 4xx 拒绝，不建立转发连接

### Requirement: JSONL 操作日志时间线
面板 SHALL 展示各 endpoint 的 JSONL 操作日志时间线（`~/.fenix-playgroup/logs/<endpoint>.jsonl` 尾部最近条目，默认 50 条，倒序），每条含时间、动作、端点与结果摘要；坏行（截断/非 JSON）MUST 跳过并计入 skipped 数，不中断渲染。日志读取为纯只读，MUST NOT 写入、轮转或截断日志文件。

#### Scenario: 时间线含真实操作留痕
- **WHEN** 用户对 win11 执行过 `playgroup exec` 与 `playgroup drive` 操作
- **THEN** 时间线按倒序展示这些操作条目，含命令摘要与结果

#### Scenario: 坏行容忍
- **WHEN** JSONL 文件尾部存在被并发写入截断的坏行
- **THEN** 坏行被跳过（响应中计 skipped），其余合法条目正常渲染

### Requirement: API 路由契约
dashboard SHALL 提供只读 API：`GET /api/playgroup/summary`（探测结果 + 端点列表）与 `GET /api/playgroup/logs/<endpoint>`（日志尾部条目）。路由 MUST 沿用既有 routes 鉴权与错误惯例；任何 playgroup 侧故障 MUST 映射为 200 + 空数据/降级标志或既有惯例的 4xx，MUST NOT 产生 5xx 或拖垮其他路由。

#### Scenario: summary 在未安装机器返回空数据标志
- **WHEN** 在未安装 playgroup 的机器请求 `/api/playgroup/summary`
- **THEN** 返回 HTTP 200 且 installed:false 语义的空载荷，核心路由不受影响

### Requirement: i18n 双语键
面板新增的全部 UI 文案 SHALL 在 `src/locales/zh-CN.ts` 与 `en-US.ts` 同步登记双语键，沿既有 dashboard-i18n 守卫约束。

#### Scenario: 双语键成对登记
- **WHEN** 面板渲染中文与英文界面
- **THEN** 所有文案均有对应语言键值，无硬编码字符串直出

### Requirement: 解耦边界（fenix 核心零感知）
fenix 核心车道（daemon、派发、验证、实现）MUST NOT import、子进程调用或配置硬依赖 playgroup 探测/日志模块；playgroup 缺席的机器上 fenix 核心测试套件 MUST 全绿。SHALL 有守卫测试断言核心模块树内无对 playgroup 集成模块的引用。

#### Scenario: 核心测试在 playgroup 缺席机器全绿
- **WHEN** 在未安装 playgroup 的环境运行 fenix 核心测试套件
- **THEN** 全部通过，无因 playgroup 缺失产生的失败或跳过的核心用例

#### Scenario: 守卫测试拦截核心反向依赖
- **WHEN** 核心模块（daemon/派发/验证车道）新增对 playgroup 集成模块的 import
- **THEN** 守卫测试失败并指出违规文件

### Requirement: SPEC 真工位验证场景（可观察性闭环）
本能力 SHALL 包含真工位验证场景：在 win11 工位实际执行只读操作——`playgroup exec win11 -- <只读文本命令>`（如 hostname）与 `playgroup drive win11 -- get_desktop_state`（默认 `--text-only` 无障碍树，不采截图则不留视觉帧）——并断言 dashboard playgroup API 的日志时间线包含这些操作记录、面板能渲染这些留痕。环境不可用（describe 未安装或端点 unreachable）SHALL 走既有 env 豁免机制跳过并留痕，MUST NOT 误判为实现失败。

#### Scenario: 真实 exec/drive 操作在 GUI 可观察
- **WHEN** 验证场景对 win11 执行只读 exec（hostname）与 drive（get_desktop_state）
- **THEN** `GET /api/playgroup/logs/win11` 时间线包含这两条操作记录，dashboard 面板渲染该时间线（用户可观察）

#### Scenario: 工位不可用走 env 豁免
- **WHEN** 验证时 describe 报未安装或 win11 unreachable
- **THEN** 场景按 env 豁免跳过并在验证报告留痕，不计为场景失败
