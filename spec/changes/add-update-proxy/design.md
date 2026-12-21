## Context

自动更新引擎分两侧：检查侧 `core/self_update.py`（daemon 进程内周期检查、`releases/latest` 查询、镜像健康探测）与应用侧 `core/self_update_apply.py`（分离编排进程内的制品 / sha256 下载与三段式换装）。两侧共四个网络出口，全部经 `urllib.request.urlopen`（默认全局 opener）发起：

| 出口 | 函数 | 阶段 |
| --- | --- | --- |
| GitHub API `releases/latest` | `self_update._http_get` | check |
| 镜像健康探测（Range GET 1 字节） | `self_update._probe_http_get` | check |
| 制品下载（流式落盘 + 墙钟） | `self_update_apply._download_file` | apply |
| sha256 校验文件下载 | `self_update_apply._http_get_bytes` | apply |

默认 opener 读进程环境变量 `http(s)_proxy`，而 daemon / dashboard 由 systemd 托管链承载、环境经 EnvironmentFile 收口，用户在页面上无法让更新走本地代理。配置面 `update:` 段现有 `enabled` / `interval_hours` / `mirror` 三键（mirror 三态靠键存在性区分），写面 `config_admin.write_update_*` 同锁 `_CONFIG_WRITE_LOCK`，读侧 `GET /api/update/mirror` 已是更新设置读侧（含 `enabled`）。页面更新页签「下载源」区 = 预设 Radio + 自定义输入 + 自动检查开关。

约束：本模块零第三方依赖（stdlib urllib，add-auto-update design D1）；`http_get` 是既有测试注入缝（`(url, headers, timeout_s) -> (status, body)`），注入时 MUST NOT 触网；`_probe_mirror_url` 依赖独立的 1 字节受限 getter（防镜像丢弃 Range 头时把整包读进 daemon 内存，code-review abf65cf3d8d9）。

界面设计约束以仓库根 `DESIGN.md` 为准；本变更新增 UI 仅为既有面板内一行「输入框 + 按钮」（复用 antd Input/Button/Typography 与既有 16/8/12 间距纪律），无偏离条款。

## Goals / Non-Goals

**Goals:**

- `update.proxy` 非空时四个出口全部经该 HTTP 代理；为空时行为与现状逐字相同（含环境变量语义）。
- 页面「检查」按钮：经输入框草稿代理探通 github.com 与 api.github.com 即算配好并保存生效；失败不落盘、原因可读。
- 代理态下 `mirror` 缺省切官方源，且永不覆写用户显式选择。
- CLI 与分离编排进程自动继承，零独立配置面。

**Non-Goals:**

- socks 代理（需 PySocks，违背零依赖纪律）；代理周期探测 / `proxy_warning` 状态键；页面其余结构改动；`GET /api/update/mirror` 端点改名。

## Decisions

**D1 opener 构造单源、不改环境变量**：引擎新增 `_build_opener(proxy)`——proxy 为空返回 `urllib.request.build_opener()`（与环境变量语义等价）；非空返回 `build_opener(ProxyHandler({"http": proxy, "https": proxy}))`。四个出口统一经它取 opener，MUST NOT 各自拼接。
- 备选「保存时改进程环境变量 `os.environ["https_proxy"]`」：拒绝——进程全局可变状态会波及 harness 子进程与环境捕获面，且多线程 dashboard 下读写竞态。
- 备选「引入 requests / PySocks」：拒绝——零依赖纪律。
- 注：显式 `ProxyHandler` 字典仍尊重 `no_proxy` 环境变量（`proxy_bypass` 路径），更新目标域不会命中，无副作用。

**D2 proxy 走显式参数、与 `http_get` 注入缝并列透传**：`fetch_latest_release` / `_probe_mirror_url` / `_check_framework` / `_check_plugins` / `run_check`（检查侧）与 `download_and_verify` / `_fetch_expected_sha256` / `_download_file` / `_http_get_bytes`（应用侧）各增 `proxy: str = ""` 关键字参数，只有真实 getter 消费它。注入缝优先：`http_get` 非 None 时 proxy 不参与（测试零触网）。
- 备选「在 `run_check` 顶部把 `_http_get` 与 proxy 绑成 partial 塞进 `http_get`」：拒绝——`_probe_mirror_url` 以 `http_get or _probe_http_get` 选 getter，绑定的全量 getter 会顶掉 1 字节探测 getter，重引 abf65cf3d8d9 修掉的整包读入缺陷。
- 备选「contextvars / 模块级当前代理」：拒绝——隐式状态，测试隔离差。

**D3 代理态 mirror 缺省在读侧推导、不写侧翻转**：`load_update_config` 中 `mirror` 键缺失（含显式 null / 非字符串垃圾值，沿既有「未表达」口径）时的缺省由 `proxy` 决定——proxy 非空 → `""`，否则 `UPDATE_MIRROR_DEFAULT`。`write_update_proxy` 不触碰 `mirror` 键。
- 备选「保存代理时写 `mirror: ""`」：拒绝——会覆写用户显式选择（如故意保留 ghfast 配代理），且每次重存代理都再翻一次；用户要求的是「默认下载源」随代理态切换，而非改写已选值。
- 读侧推导的可见效果与写侧翻转相同：保存代理后前端重拉 `GET /api/update/mirror`，Radio 即显「官方站点」；用户随后点任何 Radio 即写显式键，代理开关不再影响。

**D4 「检查」= 测试草稿 + 通过即保存，另设「清除」**：按钮测输入框值（不先落盘），探测通过后前端串行调用 `POST /api/update/proxy` 保存并重拉读侧；失败只回显原因。已保存代理时旁出「清除」小按钮写空串。
- 备选「检查与保存两按钮分离」：拒绝——用户明确定义「能通过代理访问到 github.com 就算配好了」，检查通过即完成；分离多一步且允许保存未验证的坏代理。
- 后端探测接口 `POST /api/update/proxy-check` 不读不写配置，与保存解耦（可独立测试、未来可复用）。

**D5 探测两主机、任一 HTTP 状态码即算通、两者都通才判成功**：`proxy_check` 对 `https://github.com/` 与 `https://api.github.com/` 各发一次受限 1 字节读取（单次 ≤10s）。收到任何 HTTP 状态码（含 403 限流 / 3xx）即证明经代理的 TCP+TLS 路径可用；检查阶段用 API、下载阶段用 github.com，缺一则更新必挂，故两者都通才 `ok: true`。
- 备选「只探 github.com」：拒绝——API 不可达时周期检查仍失败。
- 备选「真实调用 releases/latest」：拒绝——为 UI 按钮消耗匿名限流额度（60/h）。
- `error` 文案带失败主机与底层异常串（如「api.github.com: 连接被拒绝」），不透出代理凭证（错误串里若含用户信息，归一时已剥除——探测 URL 不含 userinfo，ProxyHandler 内部消费）。

**D6 校验正则（端口必填、允许 userinfo）**：`^https?://(?:[A-Za-z0-9._~%!$&'()*+,;=:]+@)?[A-Za-z0-9.-]+(?::\d{2,5})/?$`，归一剥尾斜杠。`socks*://` / 无协议 / 无端口 / 路径尾巴 / 查询 / 片段判非法。
- 备选「端口可选」：拒绝——`http://127.0.0.1` 这类漏写端口的笔误会静默落到 80 端口；本地代理（Clash 7890 / v2rayN 10809 / ss 1080 / 企业 3128）实践中恒带端口。
- userinfo 放行为企业代理留路；校验单源 `normalize_proxy`，与 `normalize_mirror` 同款（引擎校验、dashboard 只落盘）。

**D7 API 面：扩既有读侧 + 两条新 POST**：`GET /api/update/mirror` 响应加 `proxy`（该端点已承载 `enabled`，是事实上的更新设置读侧；改名 = 无谓 churn）。新增 `POST /api/update/proxy`（校验 400 + `invalid-proxy`；落盘 `write_update_proxy` 同锁）与 `POST /api/update/proxy-check`（格式非法 400 + `invalid-proxy`；否则恒 200 + `ok/latency_ms/error`，与 `/api/update/check`「检查失败是业务结果」口径一致）。前端 `UpdateMirrorData` 加 `proxy` 字段，新增 `setUpdateProxy` / `checkUpdateProxy`。

**D8 测试策略**：
- 引擎透传用**本地假代理**实证：`http.server` 线程绑端口 0，handler 记录收到的请求行（HTTPS 目标经 HTTP 代理即 `CONNECT host:443`）后直接关闭连接；断言假代理收到对应用 CONNECT 而非直连（TLS 握手失败属预期，归因到 `QueryError` / `ApplyError("download")`）。
- 探测接口与写接口用既有 `server_fx` / `mirror_env` 夹具 + 引擎 `http_get` 注入缝，零触网。
- 正则 / 读侧回退 / 代理态缺省用纯函数单测。
- 前端经既有构建门（tsc + esbuild）与 i18n 键完整性；不新增测试框架。

## Risks / Trade-offs

- [`https://` 代理 scheme 在 urllib 下行为随 Python 版本差异] → 正则放行但占位符、文档、文案均以 `http://` 为主形态；运行期失败可读落 `last_error`，用户可改回 `http://`。
- [代理慢速使下载撞 600s 墙钟] → 既有墙钟 + 3 次重试 + 双通道回退照常生效；download 阶段错误文案追加「可检查 update.proxy」提示。
- [用户保存的代理日后宕机] → 周期检查以网络错误落 `last_error` 并退避，页面可见；不做自动回退（配置是显式意图，与 mirror 同口径）。
- [假代理测试在 CI 上偶发端口/线程泄漏] → 端口 0 + `serve_forever` 在 daemon 线程 + `shutdown()` 于 fixture teardown，handler 永不阻塞读完整请求。
- [前端 dist 需重建才能在现有 dashboard 生效] → Deliverables 以 `reference` 声明 dist 锚点文件，实现者按既有构建命令重建。
- [知识页直接改动触碰能力页契约] → 任务行指向 `spec/knowledge/domains/knowledge-atlas/_domain.md` 契约（marker `rev` 递增、150 行硬顶、代码锚点段、溯源段追加本 SPEC），评审对照。

## Migration Plan

无迁移：`update.proxy` 键缺失即现状行为。回滚 = 删除该键（或 revert 提交）；status.json schema 不变，无数据面变更。

## Open Questions

无阻塞项。实现期自定：代理区说明文案是否点明「已配置代理时默认走官方源」（建议点明，一句话）。
