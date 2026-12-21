# 更新下载通道与镜像配置

<!-- knowledge: capability=update-download-channel rev=4
     sources=spec/knowledge/_inbox/done/2026-11-28-update-mirror-source-select.md,spec/changes/add-update-proxy -->

框架自更新的制品下载通道与代理出口面：镜像/官方直连/代理三面配置语义（mirror 缺省按代理态推导、proxy 传输层透传）、双通道回退与网络失败防线，以及用户级 config.yaml 的并发安全写面。

## 规则

- **镜像=缺省通道（缺省值按代理态读侧推导）**：`update.mirror` 的三态语义靠键存在性区分——键缺失/显式 null/非 str → 未表达选择，缺省由代理态推导：proxy 非空 → 官方直连（`""`），proxy 缺失/空 → 缺省镜像（UPDATE_MIRROR_DEFAULT）；显式空串 → 官方直连；非空字符串 → 原样作下载 URL 前缀。用户显式选择（键存在且取字符串值，含显式 `""`）不被代理保存/清除改写，派生缺省不落盘（见 ADR-418）。配置数据类的缺省值不能承载业务缺省（`mirror: str = ""` 会让「未配置」与「曾表官方直连」撞车，三态只能靠键存在性表达）。读侧不拒垃圾值（校验在写入口），以免检查面瘫痪。
- **落盘形态配合语义**：`write_update_mirror("")` 持久化空串键而非删键——「未表达选择」与「表达了反选」需要不同的持久化形态；删键会让 UI 选官方后重启又滑回默认镜像。
- **校验语义单源在引擎**：normalize_mirror 是镜像值校验单源，dashboard 侧只落盘不重复校验。
- **用户级 config.yaml 写面单源**：write_config 为整文件读-改-写（mkstemp + `_CONFIG_HEADER_COMMENT` 头注释回写 + fsync + os.replace），持 `_CONFIG_WRITE_LOCK`，只合并受管键白名单、未管段原样保留。任何新增非受管段写入（如 update.mirror）不得自起 yaml 写面，必须同锁——否则与设置页保存并发时两个整文件重写互覆盖（读-改-写竞态丢段）；落地形态=公开持锁函数委派 `_*_locked` 私有实现（write_update_mirror 同构）。
- **下载双通道候选单源**：`download_channel_urls(url, mirror)` 产出候选序——镜像在前、直连兜底、去重保序；显式官方仅直连不绕道。download_and_verify 与 _fetch_expected_sha256 都走它；逐通道 try/except、失败清半截产物，穷尽才收口 `ApplyError("download")`（文案含 "update.mirror"）。
- **慢速滴流防线**：urlopen timeout 是 socket 空闲超时，慢速滴流永不触发——每 attempt 独立墙钟 `DOWNLOAD_WALL_DEADLINE_S`（600s），read 循环内超限抛超时进既有重试链。
- **干净截断**：Content-Length 已知时 EOF 后实际字节数不足直接抛 `http.client.IncompleteRead` 进重试，不等 sha256 拦——早失败、重试快。
- **check 阶段镜像健康探测**：`_probe_mirror_url` 用 Range GET 取 1 字节、10s 超时判镜像可达性——2xx/3xx 判可用（不跟随 302 再验证），异常/4xx/5xx 记原因串；run_check 恒写 status 的 `mirror_warning` 键（探测通过写 None 清旧告警）。探测失败不改变 update_available、不计 failure_count——它是「告警」不是「检查失败」，镜像失败后 apply 双通道仍会回退直连。探针 URL=mirror 值+原路径（mirror 无 `/https://github.com` 尾巴时产物不含 github.com 段）。
- **代理=传输层正交于 mirror**：`update.proxy` 非空时更新全部网络出口（releases/latest 查询、镜像探测、制品下载、sha256 下载）经该 HTTP 代理发起，opener 构造单源 `_build_opener`（空 proxy → 默认 opener，环境变量语义不变；非空 → 专用 ProxyHandler，四个出口禁止各自拼接）；`fetch_latest_release`/`_probe_mirror_url`/`download_and_verify`/`_fetch_expected_sha256` 各带 proxy 参数沿既有 http_get 注入缝旁路透传，注入时 proxy 不参与。`proxy_check` 为代理连通性探测入口（不读不写配置）：对 github.com 与 api.github.com 各一次受限 1 字节读取，任一 HTTP 状态码即该主机通、两者都通才 ok=true，error 带失败主机与原因。校验单源 `normalize_proxy`（端口必填、socks 拒绝、剥尾斜杠、非字符串/空串按未配置回退 `""`），dashboard 写面 `write_update_proxy` 与 write_update_mirror 同锁 `_CONFIG_WRITE_LOCK` 同原子写（空串持久化为显式键、不触碰 mirror 键）。API 面：`POST /api/update/proxy` 非法值 400 + `invalid-proxy` 不落盘；`POST /api/update/proxy-check` 先校验后探测（非法 400 不发起探测），探测失败是业务结果恒 200 + ok/latency_ms/error；`GET /api/update/mirror` 响应附归一后 `proxy` 当前值（无法归一的垃圾值原样返回）。设置页「检查」按钮测输入框草稿值（不先落盘），通过即保存生效并重拉读侧；失败回显原因不落盘；已保存代理旁出「清除」按钮（写空串）。
- **生效链**：API 检查永不走镜像；配置变更对下一次编排受理生效、无需重启——保存 → `~/.fenix/config.yaml` update.mirror → 下一次「一键更新」编排受理读配置 → 制品/sha256 下载 URL 前缀替换。update.proxy 同链生效（保存 → 下一次检查/编排受理读配置 → 全部出口经代理）。
- **镜像实测与边界**（ghfast.top 推荐、社区镜像易死、无防篡改）见 `docs/help/runbooks/13-self-update.md`「配置 update.mirror 走大陆镜像」节，真相源不重复。

## 代码锚点

- 通道候选/墙钟/探测单源：`core/self_update.py`（normalize_mirror、normalize_proxy、download_channel_urls、DOWNLOAD_WALL_DEADLINE_S、_probe_mirror_url、_build_opener、proxy_check、UPDATE_MIRROR_DEFAULT）
- 用户级配置写面：`core/dashboard/data/config_admin.py`（write_config、write_update_mirror、write_update_proxy、_CONFIG_WRITE_LOCK）
- 下载源选择 UI：`core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx`（代理区：proxyDraft/检查/清除，紧邻下载源区上方）
- 守卫测试：`tests/test_self_update.py`、`tests/test_self_update_apply.py`、`tests/test_dashboard_update_api.py`

## 溯源

- 2026-11-28 2026-11-28-update-mirror-source-select（spec/knowledge/_inbox/done/2026-11-28-update-mirror-source-select.md） — 新建本能力页：折叠下载源自选与缺省镜像通道实测结论（键存在性三态、写面空串键形态、config 写面同锁纪律、双通道候选单源、墙钟/干净截断两防线、check 镜像健康探测与告警语义）
- 2026-12-21 add-update-proxy（spec/changes/add-update-proxy/） — 新增「代理=传输层正交于 mirror」规则条目（_build_opener 单源、四出口透传、proxy_check 两主机判定、normalize_proxy 端口必填 socks 拒绝、write_update_proxy 同锁、代理两 API 与页面检查/清除交互），代码锚点补 write_update_proxy 与 UpdatePanel 代理区；镜像三态主条目并入代理态缺省推导（废除「键缺失恒缺省镜像」旧表述）
