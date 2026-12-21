## Why

自动更新的四个网络出口（GitHub API 版本检查、镜像健康探测、制品下载、sha256 下载）全部走 `urllib` 默认 opener，没有配置级代理——只有进程环境变量 `https_proxy` 才会生效，而 daemon 由 systemd 托管链承载、不继承 shell 的代理变量，用户在页面上无法让更新走本地代理。用户有本地 HTTP 代理（Clash / v2rayN 等）时本可稳定直连 GitHub，却仍被迫依赖易死的社区镜像（ghfast / ghproxy）；给更新面加一个 `update.proxy` 键 + 页面「检查」按钮（经代理探通 github.com 即算配好），并由代理态把缺省下载源切到官方源，即可消除这条依赖。

## What Changes

- **新增配置键 `update.proxy`**（用户级 `~/.fenix/config.yaml`，`update:` 段第四键）：缺失/空串 = 不走代理（行为与现状逐字相同，仍沿用环境变量）；非空 = 更新的全部网络出口（API 检查、镜像探测、制品与 sha256 下载）经该 HTTP 代理。格式仅收 `http://[用户:密码@]主机:端口`（`https://` 同理），socks 拒绝并提示（socks 需第三方库，违背本模块零依赖纪律）；校验单源 `core.self_update.normalize_proxy`，与 `normalize_mirror` 同款（引擎单源、dashboard 只落盘）。
- **代理态下载源缺省切官方**：`mirror` 键**缺失**（= 用户未表达选择）时，有代理 → 官方直连，无代理 → 缺省镜像（ghfast）。用户显式选过任何源（键存在，含显式 `""`）后，代理开/关都不再改动它——不覆写用户选择，只改「未表达」时的缺省。
- **设置页「自动更新」页签加代理区**（「下载源」区上方）：输入框 + 「检查」按钮；「检查」测输入框里的值（不先落盘），经代理探 `https://github.com/` 与 `https://api.github.com/`，两者都拿到任一 HTTP 状态码才算通，回显 ✓ 与耗时并**通过即保存生效**；失败回显原因、不落盘。已保存代理时旁出「清除」小按钮（写空串）。
- **配置写面与 API**：`config_admin.write_update_proxy`（与 `write_update_mirror` 同锁 `_CONFIG_WRITE_LOCK` 同原子写）；`GET /api/update/mirror` 响应扩 `proxy` 字段（该端点已是更新设置读侧、含 `enabled`）；新增 `POST /api/update/proxy`（校验 400 + `invalid-proxy` 机器码）与 `POST /api/update/proxy-check`（经代理探测，恒 200 + `ok/latency_ms/error` 业务结果；格式非法 400 + `invalid-proxy`）。
- **引擎透传**：`UpdateConfig` 加 `proxy` 字段，`_http_get` / `_probe_http_get`（检查侧）与 `_download_file` / `_http_get_bytes`（应用侧）均按 proxy 构造 opener（proxy 为空走默认 opener，环境变量语义不变）；`fetch_latest_release` / `_probe_mirror_url` / `download_and_verify` / `_fetch_expected_sha256` 增 `proxy` 参数并沿既有 `http_get` 注入缝旁路透传。CLI `bin/fenix_update.py` 与分离编排进程共用引擎，自动继承。
- **非目标**：socks 代理；代理连通性周期探测 / `proxy_warning` 状态键（代理挂掉时检查本身会以网络错误落 `last_error`，已可见）；页面其余布局与文案结构调整。

## Capabilities

### New Capabilities

（无——本变更扩展既有 `auto-update` 能力，不新建能力。）

### Modified Capabilities

- `auto-update`：更新配置面加 `proxy` 键与代理态 `mirror` 缺省规则（MODIFIED）；新增「更新网络出口代理」「代理连通性检查」两条 Requirement（ADDED）。既有能力 spec 位于 `spec/archive/2026-12-16-add-auto-update/specs/auto-update/spec.md`，本变更以 delta spec 承载。

## Impact

- **引擎（Python）**：`core/self_update.py`（`UpdateConfig`/`load_update_config` 读 proxy 与代理态 mirror 缺省、`normalize_proxy`、opener 构造单源、`fetch_latest_release`/`_probe_mirror_url`/`run_check` 透传、`proxy_check` 探测入口）；`core/self_update_apply.py`（`download_and_verify`/`_fetch_expected_sha256`/`_download_file`/`_http_get_bytes` 透传，编排 `ApplyContext.config.proxy` 消费）。
- **配置写面**：`core/dashboard/data/config_admin.py`（`write_update_proxy` + `_write_update_proxy_locked`，同锁）。
- **dashboard API**：`core/dashboard/routes/update_routes.py`（`_api_update_proxy_post`、`_api_update_proxy_check_post`、`_api_update_mirror_get` 扩 `proxy`）；`core/dashboard/routes/base.py`（两条 POST 路由注册）。
- **前端**：`core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx`（代理区）；`core/dashboard/static/src/services/dashboard.ts`（`UpdateMirrorData.proxy`、`setUpdateProxy`、`checkUpdateProxy`）；`core/dashboard/static/src/locales/zh-CN.ts` / `en-US.ts`（`ops.update.proxy.*` 文案）；`core/dashboard/static/dist/`（构建产物）。
- **测试**：`tests/test_self_update.py`、`tests/test_dashboard_update_api.py`、`tests/test_self_update_apply.py`。
- **依赖**：零新增（stdlib `urllib.request.ProxyHandler`）。
- **兼容性**：proxy 键缺失时全部行为与现状逐字相同；status.json schema 不变。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/runbooks/13-self-update.md
  - docs/help/reference/09-config.md
  - docs/help/reference/18-api-reference.md
  - docs/help/en/runbooks/13-self-update.md
  - docs/help/en/reference/09-config.md
  - docs/help/en/reference/18-api-reference.md
knowledge_pages:
  - spec/knowledge/domains/daemon-runtime/auto-update.md
  - spec/knowledge/domains/daemon-runtime/update-download-channel.md
no_impact: null
```
