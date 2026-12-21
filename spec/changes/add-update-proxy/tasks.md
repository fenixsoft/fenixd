## Deliverables

```yaml
- path: core/self_update.py
  kind: modify
- path: core/self_update_apply.py
  kind: modify
- path: core/dashboard/data/config_admin.py
  kind: modify
- path: core/dashboard/routes/update_routes.py
  kind: modify
- path: core/dashboard/routes/base.py
  kind: modify
- path: core/dashboard/static/src/services/dashboard.ts
  kind: modify
- path: core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx
  kind: modify
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: core/dashboard/static/dist/index.html
  kind: reference   # 前端构建产物（gitignored），实现期按既有命令重建，非 git 交付物
- path: tests/test_self_update.py
  kind: modify
- path: tests/test_self_update_apply.py
  kind: modify
- path: tests/test_dashboard_update_api.py
  kind: modify
- path: docs/help/runbooks/13-self-update.md
  kind: modify
- path: docs/help/en/runbooks/13-self-update.md
  kind: modify
- path: docs/help/reference/09-config.md
  kind: modify
- path: docs/help/en/reference/09-config.md
  kind: modify
- path: docs/help/reference/18-api-reference.md
  kind: modify
- path: docs/help/en/reference/18-api-reference.md
  kind: modify
- path: docs/help/llms.txt
  kind: modify
- path: docs/help/manifest.json
  kind: modify
- path: spec/knowledge/domains/daemon-runtime/auto-update.md
  kind: modify
- path: spec/knowledge/domains/daemon-runtime/update-download-channel.md
  kind: modify
- path: spec/knowledge/domains/daemon-runtime/_domain.md
  kind: modify
```

> 执行纪律：全链按 TDD——第 1 组先写失败用例看红，第 2–5 组实现转绿，第 6 组回归门收口；每条任务在隔离 worktree 内可独立完成。Scenario 编号对应 `specs/auto-update/spec.md`。

## 1. 测试先行（红）

- [ ] 1.1 `tests/test_self_update.py`：新增 `normalize_proxy` 用例（合法：`http://127.0.0.1:7890`、`https://proxy.corp:3128`、带 userinfo `http://u:p@10.0.0.1:3128`、尾斜杠归一剥除；非法：`socks5://127.0.0.1:1080`、`127.0.0.1:7890` 无协议、`http://127.0.0.1` 无端口、带路径尾巴 / 查询 / 片段、非字符串）；`load_update_config` 用例（proxy 键缺失 / 空串 / 非字符串 → `""`；代理态 mirror 缺省：键缺失 + proxy 非空 → `""`，键缺失 + proxy 空 → `UPDATE_MIRROR_DEFAULT`，键存在（含显式 `""`）+ proxy 非空 → 原值不变）；`_build_opener` 用例（空 proxy → 默认 opener 语义；非空 → `ProxyHandler` 的 proxies 字典 http/https 同值）；`_http_get` / `_probe_http_get` 经本地假代理实证——`http.server` 线程绑端口 0，handler 记录请求行后直接关闭连接，断言假代理收到 `CONNECT api.github.com:443` 且 `fetch_latest_release` 归因 `QueryError`；`proxy_check` 用例（`http_get` 注入缝：两主机任一状态码 → ok + latency_ms；一主机抛异常 → ok=false 且 error 含主机名；探测函数不被触网的零网络路径）
- [ ] 1.2 `tests/test_self_update_apply.py`：本地假代理夹具复用 1.1 形态；`download_and_verify`（不注入 `download_impl`/`http_get`）配 proxy 时假代理收到对制品 URL 主机的 CONNECT、失败归因 `ApplyError("download")` 且 error 文案含「update.proxy」提示；`_fetch_expected_sha256` 配 proxy 时同样经假代理；`proxy=""` 时行为与现状一致（不连假代理）
- [ ] 1.3 `tests/test_dashboard_update_api.py`（复用 `server_fx` / `mirror_env` 夹具）：`GET /api/update/mirror` 含 `proxy` 字段（缺省 `""`、归一化尾斜杠）；`POST /api/update/proxy` 合法值落盘 + GET 往返、尾斜杠归一、空串清除、`socks5://` / 无协议 / 无端口 400 + `invalid-proxy`、非字符串 400、保留其他 config 键、非映射 config 拒写 400；`POST /api/update/proxy-check` 以 monkeypatch 替换引擎 `proxy_check`——合法代理 ok=true 200、探测抛错 ok=false 200 + error、非法格式 400 + `invalid-proxy` 且 `proxy_check` 未被调用；代理态缺省集成：保存 proxy 后 `GET /api/update/mirror` 的 `mirror` 为 `""`（键缺失场景）、显式 mirror 键保存后不被 proxy 保存改写

## 2. 引擎检查侧（`core/self_update.py`）

- [ ] 2.1 配置面：`UpdateConfig` 增 `proxy: str = ""`；新增 `normalize_proxy(value) -> Optional[str]`（design D6 正则 `_PROXY_VALUE_RE`，端口必填、可选 userinfo、剥尾斜杠；非字符串 / 空串 → `""`，非法 → `None`）；`load_update_config` 读 `update.proxy`（字符串 strip 采纳，其余回退 `""`）并实现代理态 mirror 缺省（design D3：`mirror` 键缺失 / 非 str 时按 proxy 非空 → `""` 否则 `UPDATE_MIRROR_DEFAULT`；键存在原样）——注意现有 `isinstance(mirror_raw, str)` 分支不变，只改 else 分支
- [ ] 2.2 opener 单源与透传：新增 `_build_opener(proxy)`（design D1：空 → `urllib.request.build_opener()`；非空 → `build_opener(ProxyHandler({"http": proxy, "https": proxy}))`）；`_http_get` / `_probe_http_get` 增 `proxy: str = ""` 关键字参数并改用 `_build_opener(proxy).open(req, timeout=...)`（异常口径不变：HTTPError 转 (code, body)，其余上抛）；`fetch_latest_release` / `_probe_mirror_url` / `_check_framework` / `_check_plugins` / `run_check` / `run_scheduled_check` 各增 `proxy` 关键字参数并在真实 getter 调用处传入（`http_get` 注入缝优先：注入时 proxy 不参与）；`run_check` 内 `cfg.proxy` 作为缺省 proxy 来源
- [ ] 2.3 探测入口：新增 `proxy_check(proxy: str, *, http_get=None, timeout_s=10.0) -> dict`——先 `normalize_proxy`（非法返回 `{"ok": False, "error": "代理地址格式非法", "invalid": True}`）；对 `https://github.com/` 与 `https://api.github.com/` 逐个用受限 1 字节 getter（缺省 `_probe_http_get`，带 proxy）探测，任一 HTTP 状态码即该主机通；两主机均通 → `{"ok": True, "latency_ms": <总耗时>, "error": None}`；任一失败 → `{"ok": False, "latency_ms": ..., "error": "<host>: <异常串>"}`；不读不写配置

## 3. 引擎应用侧（`core/self_update_apply.py`）

- [ ] 3.1 `_download_file` / `_http_get_bytes` 增 `proxy: str = ""` 参数，urlopen 改为 `self_update._build_opener(proxy).open(req, timeout=...)`（重试 / 墙钟 / 干净截断 / 异常归因口径全部不变）；`download_and_verify` / `_fetch_expected_sha256` 增 `proxy: str = ""` 参数并透传到每次 `_download_file` / getter 调用；download 阶段 `ApplyError` 文案在既有「可配置 update.mirror」后追加「或检查 update.proxy」
- [ ] 3.2 两处 `download_and_verify(...)` 调用（插件 zip 与框架制品）在 `mirror=ctx.config.mirror` 旁增 `proxy=(ctx.config.proxy if ctx.config else "")`；确认编排入口 `ctx.config = load_update_config()` 路径无需额外改动（CLI 同理经 `run_check(config=cfg)` 自动继承）

## 4. 配置写面与 API

- [ ] 4.1 `core/dashboard/data/config_admin.py`：新增 `write_update_proxy(proxy)` + `_write_update_proxy_locked`，与 `write_update_mirror` 同构——持 `_CONFIG_WRITE_LOCK`、`_read_yaml_dict` 顶层守卫、`_atomic_write_yaml` 原子写；`seg["proxy"] = proxy`（空串持久化为显式键，永不删除）；不触碰 `mirror` 键；返回 `{"ok", "error", "proxy", "path"}`；模块头注释的 `_write_update_*_locked` 清单同步补一行
- [ ] 4.2 `core/dashboard/routes/update_routes.py`：`_api_update_mirror_get` 响应增 `proxy`（`normalize_proxy(cfg.proxy)` 归一，None 时原样；异常回退 `""`）；新增 `_api_update_proxy_post`（body `proxy` 非字符串 / 归一失败 → 400 + `invalid-proxy`；`write_update_proxy` 落盘，OSError → 500，`ok:false` → 400 + `config-invalid`；成功 → `{"ok": True, "proxy": normalized}`）；新增 `_api_update_proxy_check_post`（body `proxy` 非字符串或 `normalize_proxy` 为 None → 400 + `invalid-proxy` 不探测；否则调 `proxy_check`，异常自吞 → `{"ok": False, "error": ...}`；恒 200 回 `{"ok", "latency_ms", "error"}`）
- [ ] 4.3 `core/dashboard/routes/base.py`：POST 路由表在 `/api/update/auto-check` 后注册 `("exact", "/api/update/proxy", _post_update_proxy)` 与 `("exact", "/api/update/proxy-check", _post_update_proxy_check)`，mixin 方法名与 update_routes 对齐，注释注明机器码

## 5. 前端（设置页「自动更新」页签）

- [ ] 5.1 `core/dashboard/static/src/services/dashboard.ts`：`UpdateMirrorData` 增 `proxy: string`（注释：空串 = 未配置）；新增 `setUpdateProxy(proxy)`（POST `/api/update/proxy`，返回 `{ok, proxy}`，非法 400 + `invalid-proxy`）与 `checkUpdateProxy(proxy)`（POST `/api/update/proxy-check`，返回 `{ok, latency_ms, error}`；非法 400 + `invalid-proxy`）
- [ ] 5.2 `core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx`：在「下载源」标题上方新增代理区——`Typography.Text strong` 标题 + 一行 `Space wrap`：`Input`（占位 `http://127.0.0.1:7890`，宽 360 / maxWidth 100%，初值 `mirrorData.proxy`，受控 `proxyDraft`）+ `Button「检查」`（loading `proxyChecking`，草稿 trim 为空时 disabled）+ `mirrorData.proxy` 非空时 `Button type="link"「清除」`；检查流程（design D4）：`checkUpdateProxy(draft)` → ok 时 `message.success(✓ 耗时)` → `setUpdateProxy(draft)` → 重拉 `getUpdateMirror()` 同步 `mirrorData`（下载源 Radio 按代理态缺省刷新、`customDraft` 同步）；失败 `message.error(error)` 不落盘；清除：`modal.confirm` 后 `setUpdateProxy('')` 并重拉；重入守卫 `proxyInFlight` ref（同 `mirrorInFlight` 口径）；保存 / 清除后若 `customActive` 为真且新 mirror 命中预设则复位（复用 `applyMirror` 既有逻辑口径）；`getUpdateMirror` 首载 `.then` 内同步 `proxyDraft = d.proxy`
- [ ] 5.3 i18n（`zh-CN.ts` / `en-US.ts` 同批，紧邻 `ops.update.mirror.*` 键）：`ops.update.proxy.title`（代理 / Proxy）、`ops.update.proxy.placeholder`、`ops.update.proxy.check`（检查 / Check）、`ops.update.proxy.checking`、`ops.update.proxy.ok`（✓ 经代理可达 GitHub（{ms} ms），已保存 / ✓ GitHub reachable via proxy ({ms} ms), saved）、`ops.update.proxy.failed`（代理检查失败：{reason} / Proxy check failed: {reason}）、`ops.update.proxy.cleared`、`ops.update.proxy.clear`（清除 / Clear）、`ops.update.proxy.clearConfirm`、`ops.update.proxy.desc`（配置后更新检查与下载全部经该 HTTP 代理；检查通过即保存。已配置代理时默认下载源为官方站点，仍可手动改。/ With a proxy configured, update checks and downloads all go through it; a passing check saves it. The default download source becomes GitHub official while a proxy is set; you can still change it manually.）；`ops.update.mirror.desc` 末尾补一句代理态缺省说明
- [ ] 5.4 重建前端 dist：按 `core/dashboard/static/package.json` 既有 `build` 脚本重建（`pnpm run build` 或仓库既有构建入口），`tsc` 零错误；用 playwright-cli 打开本地 dashboard 设置页「自动更新」页签截图（存 `.history/`）核对代理区布局（桌面 1920×1080 与窄屏 <768px 两档，输入框 maxWidth 生效不越界）

## 6. 回归门

- [ ] 6.1 跑 `pytest tests/test_self_update.py tests/test_self_update_apply.py tests/test_dashboard_update_api.py tests/test_self_update_rescue.py -q` 全绿；再跑 `pytest tests/ -q -k "self_update or update_api"` 兜底；确认无假代理线程 / 端口泄漏（pytest 结束进程正常退出）

## 7. 文档与知识页

- [ ] 7.1 按 `/fenix-docs` 开工（读 ADR-409 与写作契约）：`docs/help/runbooks/13-self-update.md` + `docs/help/en/runbooks/13-self-update.md` 在「配置 update.mirror 走大陆镜像」节后新增「配置 update.proxy 走本地代理」节（格式与端口必填、页面「检查」= 探 github.com + api.github.com 通过即保存、代理态默认官方源且不覆写显式选择、socks 不支持、代理故障时 last_error 形态与处置）中英同批；`docs/help/reference/09-config.md` + en 的 `update` 表增 `update.proxy` 行（默认空、范围 `http://[user:pass@]host:port`、生效方式=下一次检查 / 编排受理、代理态 mirror 缺省说明）；`docs/help/reference/18-api-reference.md` + en 的 update 表增 `POST /api/update/proxy` 与 `POST /api/update/proxy-check` 两行、`GET /api/update/mirror` 行补「含 proxy」；随后再生成 llms.txt 与 manifest.json 并跑 docs-lint
- [ ] 7.2 知识页（遵守能力页契约 `spec/knowledge/domains/knowledge-atlas/_domain.md`：marker `rev` 递增、150 行硬顶、代码锚点段、溯源段追加本 SPEC `spec/changes/add-update-proxy`）：`spec/knowledge/domains/daemon-runtime/auto-update.md` 的「配置面」规则改为四键并补代理态 mirror 缺省与代理透传一句、代码锚点补 `normalize_proxy` / `_build_opener` / `proxy_check`；`spec/knowledge/domains/daemon-runtime/update-download-channel.md` 新增规则条目「代理=传输层正交于 mirror：`_build_opener` 单源、四出口经代理、空 proxy 环境变量语义不变、`proxy_check` 两主机任一状态码即通 / 两者都通才 ok、校验单源 `normalize_proxy` 端口必填 socks 拒绝、`write_update_proxy` 同锁」，代码锚点补 `config_admin.write_update_proxy` 与 `UpdatePanel.tsx` 代理区，`_domain.md` 导航页两行简介同步（auto-update 行加「update.proxy 代理」、update-download-channel 行加「代理通道」）
