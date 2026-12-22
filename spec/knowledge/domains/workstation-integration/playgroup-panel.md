# Playgroup 数据面与接口契约（dashboard 条件模块）

<!-- knowledge: capability=playgroup-panel rev=4
     sources=spec/changes/add-playgroup-integration,spec/changes/add-integration-verify,spec/changes/add-iv-workstation-flavors -->

Fenix Harness 侧 playgroup 集成的数据面与接口契约（独立仓 fenixd-playgroup，设计真相源
`docs/plans/2026-12-02-fenixd-playgroup.md` §9）：把工位健康、桌面实况与操作留痕
以只读 API 形态提供给消费方——现行消费方是集成验证车道与时间轴轮次弹窗（见
`integration-verify` / `integration-verify-timeline`）。原 overview 常驻面板 UI
已整体移除（工位状态卡 / viewer iframe / JSONL 时间线三要求随迁，观察职责由
integration-verify-timeline 承接）；未安装时接口隐身，对 fenix 核心零侵入。

## 规则

- 探测为双面判定：`~/.fenix-playgroup/registry.json` 存在且可解析，且 `python3 -m playgroup describe --json`（cwd=`/root/fenixd-playgroup`，子进程 5s 超时）返回 `installed:true`——两面同时命中才视为已安装。registry 缺失/不可解析、describe 失败/超时/`installed:false` 一律统一映射「未安装」语义，不区分具体原因。
- 探测结果进程内缓存 TTL 60s，避免每次渲染/轮询 spawn 子进程；探测失败不产生告警、不重试、不建 daemon 级后台任务（零轮询纪律）。
- 未安装语义在 API 层恒为 HTTP 200 + `installed:false` 空载荷（禁 5xx），消费方按未安装隐身处理——不报错、不崩溃、不影响其他路由。
- viewer 实况经 dashboard 同源反代 `/api/playgroup/viewer/<endpoint>/…` 提供：代理只允许转发到 registry 登记的 viewer 地址（SSRF 白名单单源 `get_viewer_target`），端点未登记 / viewer 未登记 / 上游不可达一律 404 拒绝，不建立转发连接、不区分具体原因。普通 GET 经 http.client 转发（响应头白名单 + 体截断上限）；noVNC WebSocket 升级请求走原始 TCP 双向隧道透传握手与帧（websockify 主路径），特定部署形态下透传受阻时按帮助文档的 frp 注记回退（为 viewer 端口加 frp 透传直连）。反代路由与接口形态的现行消费方是集成验证轮次弹窗（见 `integration-verify-timeline`）。
- 操作日志经 `GET /api/playgroup/logs/<endpoint>` 尾读 `~/.fenix-playgroup/logs/<endpoint>.jsonl`（默认 50 条，最新在前倒序），每条含时间、命令、端点与结果摘要；坏行（并发写入截断/非 JSON）跳过并计入 skipped 数，不中断返回。日志读取纯只读：不写入、不轮转、不截断日志文件。
- 日志载荷卫生：字段按白名单透传（ts/command/endpoint/args/result/duration_ms/outcome），对方仓未来新增字段（可能含敏感面）不自动外泄进 dashboard API；超长字符串字段截断为摘要，原文完整性由 JSONL 文件本体承担。
- API 只读三端点（面板移除后保留，供集成验证车道与轮次弹窗消费）：`GET /api/playgroup/summary`（探测汇总 + 端点公开字段白名单）、`GET /api/playgroup/logs/<endpoint>`（日志尾读）、`GET /api/playgroup/viewer/<endpoint>/<path>`（viewer 反代）。沿既有 routes 鉴权与错误惯例；端点名走 charset 白名单初筛（拒绝路径分隔符/空白/`..`），logs 端点另有 resolve 归属校验兜底。
- summary 端点形态字段（add-iv-workstation-flavors）：公开白名单新增 `flavor`（端点形态 id，registry 缺字段输出 `windows`）、`viewer_kind`（`vnc` | `terminal` | null——`windows` / `android` 且有 viewer 为 `vnc`，`windows-ssh` / `linux-ssh` 且有 viewer 为 `terminal`，无 viewer 为 null）与 `terminal_available`（端点登记了 `terminal` 字段即为 true；终端页地址仍由 `viewer` 承载）。describe 的 `capabilities` 布尔键（`windows_ssh` / `linux_ssh` / `android` / `terminal`）原样透出、缺失键不补造。SSH / adb 地址与凭据引用仍 MUST NOT 下发。
- 解耦边界：fenix 核心车道（daemon、派发、验证、实现）对 playgroup 零感知——core/ 树内允许引用 playgroup 集成模块的文件白名单为四件（数据模块本体、路由模块、server.py 注册级接触、`core/integration_verify.py` 集成验证车道消费单点）；`-m playgroup` CLI 子进程字面量在白名单外禁出现（防绕过 import 走 subprocess 消费）。playgroup 缺席的机器上 fenix 核心测试套件全绿（裁定详见 `adr/ADR-390`）。
- Fenix Harness 不修改 fenixd-playgroup 仓任何文件；工位容器生命周期管理能力留在对方仓 CLI（集成验证车道经 `create/destroy` 调用消费，见 `integration-verify`），dashboard 探测面不做 daemon 级轮询、告警或自动重试。
- registry 属主与 dashboard 进程不一致导致不可读时，按「未安装」语义降级呈现（部署要求 registry 属主与 dashboard 进程一致）。

## 代码锚点

- 数据面单源：`core/dashboard/data/playgroup.py`（探测双面、TTL 缓存、未安装统一映射、JSONL 尾读与载荷卫生）
- 路由层：`core/dashboard/routes/playgroup_routes.py`（三 GET 端点、viewer SSRF 白名单反代与 websocket 透传）
- 注册接触点：`core/dashboard/server.py`（路由 mixin 挂载与 HELP_DOC_ORDER 登记；解耦白名单之一）
- 车道消费单点：`core/integration_verify.py`（白名单四件之一，容器编排与探测的 CLI 消费收敛此处）
- 守卫测试：`tests/test_dashboard_playgroup.py`（探测语义/TTL/坏行容忍/未安装 200/SSRF 拒绝）、`tests/test_core_playgroup_decoupling_guard.py`（import 扫描 + CLI 字面量扫描 + 空 HOME 缺席环境抽样全绿；白名单四件固化）

## 溯源

- 2026-12-04 add-playgroup-integration（spec/changes/add-playgroup-integration/） — 新建本页：探测双面与未安装统一语义、工位状态卡、viewer 同源反代（SSRF 白名单）、JSONL 时间线尾读与载荷卫生、解耦守卫与真工位只读验证场景
- 2026-12-04 add-integration-verify（spec/changes/add-integration-verify/） — overview 常驻面板整体移除（用户裁决：工位观察与概览页错位）：状态卡/viewer iframe/JSONL 时间线三条面板 UI 规则随迁出本页（观察职责由 integration-verify-timeline 承接），探测语义与 `/api/playgroup/*` 三端点保留；解耦白名单收编 core/integration_verify.py（集成验证车道对 CLI 的消费单点），前端面板组件文件删除
- 2026-12-14 add-iv-workstation-flavors（spec/changes/add-iv-workstation-flavors/） — summary 端点白名单新增 flavor / viewer_kind / terminal_available，capabilities 新布尔键原样透出；敏感面（ssh/adb/creds）仍不下发
