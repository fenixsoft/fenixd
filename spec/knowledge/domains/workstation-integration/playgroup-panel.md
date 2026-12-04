# Playgroup 工位面板（dashboard 条件模块）

<!-- knowledge: capability=playgroup-panel rev=2
     sources=spec/changes/add-playgroup-integration;spec/changes/add-integration-verify -->

fenixd 侧 playgroup 观察面的探测语义与接口契约（原 overview 常驻面板能力，
面板 UI 已随 add-integration-verify 整体移除）：把 fenixd-playgroup（独立仓，
设计真相源 `docs/plans/2026-12-02-fenixd-playgroup.md` §9）交付的 Windows
测试工位的健康状态、桌面实况与操作留痕带进用户视野；未安装时整块隐身，
对 fenix 核心零侵入。面板三要求（状态卡 / viewer iframe / JSONL 时间线）
的 UI 职责已迁 `integration-verify-timeline` 能力（SPEC 详情页时间轴节点与
轮次弹窗），本页保留的规则段是探测/接口/解耦语义的现行真相源。

## 规则

- 探测为双面判定：`~/.fenix-playgroup/registry.json` 存在且可解析，且 `python3 -m playgroup describe --json`（cwd=`/root/fenixd-playgroup`，子进程 5s 超时）返回 `installed:true`——两面同时命中才视为已安装。registry 缺失/不可解析、describe 失败/超时/`installed:false` 一律统一映射「未安装」语义，不区分具体原因。
- 探测结果进程内缓存 TTL 60s，避免每次面板渲染 spawn 子进程；探测失败不产生告警、不重试、不建 daemon 级后台任务（零轮询纪律）。
- 未安装语义在 API 层恒为 HTTP 200 + `installed:false` 空载荷（禁 5xx），前端组件渲染 null 整块隐藏——不报错、不崩溃、不拖慢首屏、不影响其他路由。
- 工位状态卡按 describe 返回的端点逐个渲染：端点名、形态（container/physical）、健康（healthy/unreachable）与 viewer 端口信息；unreachable 端点以降级样式呈现并标注原因，不阻塞其他端点渲染（容器已停止属正常状态，不是错误）。
- viewer 实况经 dashboard 同源反代 `/api/playgroup/viewer/<endpoint>/…` 以 iframe 嵌入：代理只允许转发到 registry 登记的 viewer 地址（SSRF 白名单单源 `get_viewer_target`），端点未登记 / viewer 未登记 / 上游不可达一律 404 拒绝，不建立转发连接、不区分具体原因。普通 GET 经 http.client 转发（响应头白名单 + 体截断上限）；noVNC WebSocket 升级请求走原始 TCP 双向隧道透传握手与帧（websockify 主路径），特定部署形态下透传受阻时按帮助文档的 frp 注记回退（为 viewer 端口加 frp 透传直连）。
- 操作日志时间线读 `~/.fenix-playgroup/logs/<endpoint>.jsonl` 尾部（默认 50 条，最新在前倒序），每条含时间、命令、端点与结果摘要；坏行（并发写入截断/非 JSON）跳过并计入 skipped 数，不中断渲染。日志读取纯只读：不写入、不轮转、不截断日志文件。
- 日志载荷卫生：字段按白名单透传（ts/command/endpoint/args/result/duration_ms/outcome），对方仓未来新增字段（可能含敏感面）不自动外泄进 dashboard API；超长字符串字段截断为摘要，原文完整性由 JSONL 文件本体承担。
- API 只读三端点：`GET /api/playgroup/summary`（探测汇总 + 端点公开字段白名单）、`GET /api/playgroup/logs/<endpoint>`（日志尾读）、`GET /api/playgroup/viewer/<endpoint>/<path>`（viewer 反代）。沿既有 routes 鉴权与错误惯例；端点名走 charset 白名单初筛（拒绝路径分隔符/空白/`..`），logs 端点另有 resolve 归属校验兜底。
- 面板全部 UI 文案在 `src/locales/zh-CN.ts` 与 `en-US.ts` 成对登记双语键，无硬编码字符串直出（沿 dashboard i18n 守卫约束）。
- 解耦边界：fenix 核心车道（daemon、派发、验证、实现）对 playgroup 零感知——core/ 树内允许引用 playgroup 集成模块的文件白名单仅三件（数据模块本体、路由模块、server.py 注册级接触）；`-m playgroup` CLI 子进程字面量在白名单外禁出现（防绕过 import 走 subprocess 消费）。playgroup 缺席的机器上 fenix 核心测试套件全绿（裁定详见 `adr/ADR-390`）。
- fenixd 对 fenixd-playgroup 仓单向只读消费既有契约（registry / describe / exec / drive / JSONL / 8006 系 viewer），MUST NOT 修改对方仓任何文件；工位生命周期管理（create/destroy）与多工位调度留在对方仓 CLI，fenixd 侧不做 daemon 级轮询、告警或自动重试。
- registry 属主与 dashboard 进程不一致导致不可读时，按「未安装」语义降级呈现（部署要求 registry 属主与 dashboard 进程一致）。

## 关键行为

- 回归场景对真实工位执行只读闭环：`playgroup exec win11 -- <只读文本命令>`（如 hostname）与 `playgroup drive win11 -- get_desktop_state`（默认 `--text-only` 无障碍树，不采视觉帧），随后断言 `/api/playgroup/logs/win11` 时间线含这些操作记录、面板渲染该时间线——用户在 GUI 中可观察真实操作留痕。
- 工位环境不可用（describe 未安装或端点 unreachable）时，场景走既有 env 豁免机制跳过并留痕，不计为场景失败。

## 代码锚点

- 数据面单源：`core/dashboard/data/playgroup.py`（探测双面、TTL 缓存、未安装统一映射、JSONL 尾读与载荷卫生）
- 路由层：`core/dashboard/routes/playgroup_routes.py`（三 GET 端点、viewer SSRF 白名单反代与 websocket 透传）
- 注册接触点：`core/dashboard/server.py`（路由 mixin 挂载与 HELP_DOC_ORDER 登记；解耦白名单三件之一）
- 前端面板：`core/dashboard/static/src/pages/overview/components/PlaygroupPanel.tsx`（条件挂载于 `overview/index.tsx`；双语键在 `src/locales/zh-CN.ts` / `en-US.ts`）
- 守卫测试：`tests/test_dashboard_playgroup.py`（探测语义/TTL/坏行容忍/未安装 200/SSRF 拒绝）、`tests/test_core_playgroup_decoupling_guard.py`（import 扫描 + CLI 字面量扫描 + 空 HOME 缺席环境抽样全绿）

## 溯源

- 2026-12-04 add-playgroup-integration（spec/changes/add-playgroup-integration/） — 新建本页：探测双面与未安装统一语义、工位状态卡、viewer 同源反代（SSRF 白名单）、JSONL 时间线尾读与载荷卫生、解耦守卫与真工位只读验证场景
- 2026-12-04 add-integration-verify（spec/changes/add-integration-verify/） — overview 常驻面板整体移除（用户裁决：工位观察与概览页错位），探测语义与 viewer 反代契约由 integration-verify/integration-verify-timeline 能力重声明承接，`/api/playgroup/*` 三端点保留；解耦白名单收编 core/integration_verify.py（集成验证车道对 CLI 的消费单点）
