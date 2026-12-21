# auto-update Specification（Delta）

> 既有能力 spec：`spec/archive/2026-12-16-add-auto-update/specs/auto-update/spec.md`。本 delta 扩展「更新配置面」（MODIFIED，全文回填）并新增代理相关两条 Requirement（ADDED）；未列出的 Requirement 原样有效。

## MODIFIED Requirements

### Requirement: 更新配置面

用户级配置 SHALL 维护 `update:` 段四键：`enabled`（检查开关，默认开）、`interval_hours`（检查间隔，默认 24）、`mirror`（制品下载镜像前缀，三态靠键存在性区分）、`proxy`（更新网络出口 HTTP 代理，缺失/空串 = 不走代理）。配置变更对下一次检查生效；关闭开关后 daemon 不再自动检查，但 dashboard 手动「立即检查」仍可用。

`mirror` 键**缺失** / 显式 null / 非字符串垃圾值（既有「未表达」口径，与引擎 `isinstance(mirror_raw, str)` 分支一致）时的缺省通道 SHALL 随代理态切换：`proxy` 非空 → 官方直连（`""`），`proxy` 缺失/空 → 缺省镜像（`UPDATE_MIRROR_DEFAULT`）。键存在且取字符串值（含显式 `""`）即为用户显式选择，代理保存/清除 MUST NOT 改写它——代理只改「未表达」时的缺省，不覆写用户选择。

`proxy` 值校验语义 SHALL 单源在引擎 `core.self_update.normalize_proxy`（dashboard 写面只落盘不重复校验）：仅接受 `http://` 或 `https://` 协议 + 可选 `用户:密码@` + 主机 + **必填**端口（可带尾斜杠，归一时剥除）；`socks*://`、无协议、无端口、查询/片段/路径尾巴一律判非法。读侧（`load_update_config`）不拒垃圾值：非字符串或空串按「未配置代理」回退 `""`，以免检查面瘫痪。

#### Scenario: 关闭自动检查

- **WHEN** 用户配置 `update.enabled: false`
- **THEN** daemon 周期检查不再触发，dashboard 手动检查入口仍可用

#### Scenario: 自定义镜像下载

- **WHEN** 用户配置了 `update.mirror` 前缀且触发更新下载
- **THEN** 制品下载 URL 走镜像前缀，sha256 校验口径不变

#### Scenario: 代理态下未表达选择的缺省源为官方

- **WHEN** 用户保存了非空 `update.proxy` 且 `update.mirror` 键缺失，打开更新页签
- **THEN** `GET /api/update/mirror` 返回 `mirror: ""`，下载源 Radio 显示「官方站点」；触发下载时制品与 sha256 走官方直连（经代理）

#### Scenario: 代理不改写用户显式选择

- **WHEN** 用户已显式选择镜像（如 ghfast，`update.mirror` 键存在）后保存非空 `update.proxy`
- **THEN** `update.mirror` 保持用户选择值不变，`config.yaml` 中该键未被改写，下载仍走该镜像（经代理）

#### Scenario: 清除代理后缺省源回到镜像

- **WHEN** 用户清除 `update.proxy`（写空串）且 `update.mirror` 键缺失
- **THEN** 缺省下载通道回到缺省镜像（ghfast），`GET /api/update/mirror` 返回 `mirror` 为该镜像预设 URL

#### Scenario: 代理值格式校验

- **WHEN** 以 `socks5://127.0.0.1:1080`、`127.0.0.1:7890`（无协议）或 `http://127.0.0.1`（无端口）调用 `POST /api/update/proxy`
- **THEN** 400 + 机器码 `invalid-proxy`，不落盘

## ADDED Requirements

### Requirement: 更新网络出口代理

`update.proxy` 非空时，更新引擎的全部网络出口——GitHub `releases/latest` API 查询、镜像健康探测、制品下载、sha256 校验文件下载——MUST 经该 HTTP 代理发起（`urllib.request.ProxyHandler({"http": proxy, "https": proxy})` 构造专用 opener）；代理为空时 MUST 沿用默认 opener（环境变量 `https_proxy` 语义与现状逐字相同）。代理是传输层设置，与 `mirror`（URL 层）正交：两者同时配置时镜像 URL 亦经代理。opener 构造 MUST 单源（一个按 proxy 产 opener 的引擎函数），四个出口 MUST NOT 各自拼接代理；既有 `http_get` 测试注入缝语义不变（注入时 proxy 不参与）。CLI `bin/fenix_update.py` 与分离编排进程 MUST 经 `load_update_config` 自动继承 proxy，不设独立配置面。

#### Scenario: 配置代理后检查经代理

- **WHEN** 配置 `update.proxy` 为本地假代理地址（测试内 `http.server` 线程，记录收到的 `CONNECT api.github.com:443`）且触发检查
- **THEN** 假代理收到对 `api.github.com:443` 的 CONNECT 请求（而非直连），检查以该代理断连的网络错误归因落 `last_error`

#### Scenario: 配置代理后下载与校验文件经代理

- **WHEN** 配置 `update.proxy` 且触发 `download_and_verify`（`http_get` 注入缝未注入、`download_impl` 未注入）
- **THEN** 制品与 `.sha256` 文件的请求均经该代理发出（假代理记录到对应用 CONNECT）

#### Scenario: 代理为空沿用环境变量

- **WHEN** `update.proxy` 缺失/空串且进程环境设 `https_proxy`
- **THEN** 引擎 opener 的代理取自环境变量（与现状一致），不因本变更改变行为

#### Scenario: 代理不可达时检查失败原因可读

- **WHEN** `update.proxy` 指向未监听端口且触发检查
- **THEN** 检查以 `QueryError`（含连接失败原因）落 `status.last_error`，按既有退避重试，不抛未归因异常

### Requirement: 代理连通性检查

dashboard SHALL 提供 `POST /api/update/proxy-check`（body `{"proxy": "<url>"}`）：先经 `normalize_proxy` 校验（非法 400 + `invalid-proxy`，不发起探测），再以该代理值（**不读、不写配置**）对 `https://github.com/` 与 `https://api.github.com/` 各发一次轻量请求（受限 1 字节读取，单次超时 ≤10s），两者均收到任一 HTTP 状态码即判通；响应恒 200 + `{ok, latency_ms, error}`（探测失败是业务结果而非 HTTP 错误），任一主机失败时 `error` MUST 指明失败主机与原因。探测入口 SHALL 在引擎单源（`core.self_update.proxy_check`，带 `http_get` 注入缝）。

dashboard SHALL 提供 `POST /api/update/proxy`：非空值经 `normalize_proxy` 校验后由 `config_admin.write_update_proxy` 落盘（与 `write_update_mirror` 同锁 `_CONFIG_WRITE_LOCK`、同原子写惯例），空串 = 清除代理；`GET /api/update/mirror` 响应 MUST 附带 `proxy` 当前值（归一化后，无法归一的垃圾值原样返回）。

更新页签代理区（「下载源」区上方）SHALL 以此实现「检查」按钮：测输入框草稿值；通过即回显 ✓ 与耗时、调用 `POST /api/update/proxy` 保存生效、重拉更新设置读侧（下载源 Radio 按代理态缺省规则刷新）；失败回显原因、不落盘。已保存代理时旁出「清除」小按钮（写空串）。文案 SHALL 经 i18n 目录（zh-CN / en-US 同批）。

#### Scenario: 代理可直达 GitHub 检查通过并保存

- **WHEN** 用户输入可达的本地代理地址并点「检查」（引擎探测注入缝返回两主机 2xx）
- **THEN** 响应 `ok: true` 与 `latency_ms`，代理值落盘到 `~/.fenix/config.yaml` 的 `update.proxy`；页面重拉后代理区显示已保存值、下载源 Radio 按「代理态缺省」规则呈现

#### Scenario: 代理不可达检查失败不保存

- **WHEN** 用户输入未监听的代理地址并点「检查」（探测注入缝抛连接拒绝）
- **THEN** 响应 `ok: false` 与可读原因，`update.proxy` 不被改写，页面不显示已保存

#### Scenario: 仅一个主机可达判失败

- **WHEN** 代理能拿到 `github.com` 响应但 `api.github.com` 连接失败
- **THEN** 响应 `ok: false`，`error` 指明 `api.github.com` 与原因

#### Scenario: 检查接口对非法格式不探测

- **WHEN** 以 `socks5://127.0.0.1:1080` 调用 `POST /api/update/proxy-check`
- **THEN** 400 + `invalid-proxy`，探测函数未被调用

#### Scenario: 保存接口非法值拒绝与合法值往返

- **WHEN** 以 `http://127.0.0.1:7890/`（尾斜杠）调用 `POST /api/update/proxy`
- **THEN** 落盘归一值 `http://127.0.0.1:7890`，`GET /api/update/mirror` 返回 `proxy: "http://127.0.0.1:7890"`；以 `socks5://...` 调用则 400 + `invalid-proxy`，配置文件不变

#### Scenario: 清除代理

- **WHEN** 已保存代理时点击「清除」（`POST /api/update/proxy` body `proxy: ""`）
- **THEN** `update.proxy` 写为空串，`GET /api/update/mirror` 返回 `proxy: ""`，页面重拉后代理输入框为空、「清除」按钮消失
