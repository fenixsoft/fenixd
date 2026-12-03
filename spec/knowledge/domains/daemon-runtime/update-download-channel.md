# 更新下载通道与镜像配置

<!-- knowledge: capability=update-download-channel rev=1
     sources=spec/knowledge/_inbox/done/2026-11-28-update-mirror-source-select.md -->

框架自更新的制品下载通道面：缺省走大陆镜像、显式反选官方直连、双通道回退与三类网络失败防线，以及用户级 config.yaml 的并发安全写面。

## 规则

- **镜像=缺省通道**：`update.mirror` 的三态语义靠键存在性区分——键缺失/非 str → 缺省镜像通道（UPDATE_MIRROR_DEFAULT）；显式空串 → 官方直连；非空字符串 → 原样作下载 URL 前缀。配置数据类的缺省值不能承载业务缺省（`mirror: str = ""` 会让「未配置」与「曾表官方直连」撞车，三态只能靠键存在性表达）。读侧不拒垃圾值（校验在写入口），以免检查面瘫痪。
- **落盘形态配合语义**：`write_update_mirror("")` 持久化空串键而非删键——「未表达选择」与「表达了反选」需要不同的持久化形态；删键会让 UI 选官方后重启又滑回默认镜像。
- **校验语义单源在引擎**：normalize_mirror 是镜像值校验单源，dashboard 侧只落盘不重复校验。
- **用户级 config.yaml 写面单源**：write_config 为整文件读-改-写（mkstemp + `_CONFIG_HEADER_COMMENT` 头注释回写 + fsync + os.replace），持 `_CONFIG_WRITE_LOCK`，只合并受管键白名单、未管段原样保留。任何新增非受管段写入（如 update.mirror）不得自起 yaml 写面，必须同锁——否则与设置页保存并发时两个整文件重写互覆盖（读-改-写竞态丢段）；落地形态=公开持锁函数委派 `_*_locked` 私有实现（write_update_mirror 同构）。
- **下载双通道候选单源**：`download_channel_urls(url, mirror)` 产出候选序——镜像在前、直连兜底、去重保序；显式官方仅直连不绕道。download_and_verify 与 _fetch_expected_sha256 都走它；逐通道 try/except、失败清半截产物，穷尽才收口 `ApplyError("download")`（文案含 "update.mirror"）。
- **慢速滴流防线**：urlopen timeout 是 socket 空闲超时，慢速滴流永不触发——每 attempt 独立墙钟 `DOWNLOAD_WALL_DEADLINE_S`（600s），read 循环内超限抛超时进既有重试链。
- **干净截断**：Content-Length 已知时 EOF 后实际字节数不足直接抛 `http.client.IncompleteRead` 进重试，不等 sha256 拦——早失败、重试快。
- **check 阶段镜像健康探测**：`_probe_mirror_url` 用 Range GET 取 1 字节、10s 超时判镜像可达性——2xx/3xx 判可用（不跟随 302 再验证），异常/4xx/5xx 记原因串；run_check 恒写 status 的 `mirror_warning` 键（探测通过写 None 清旧告警）。探测失败不改变 update_available、不计 failure_count——它是「告警」不是「检查失败」，镜像失败后 apply 双通道仍会回退直连。探针 URL=mirror 值+原路径（mirror 无 `/https://github.com` 尾巴时产物不含 github.com 段）。
- **生效链**：API 检查永不走镜像；配置变更对下一次编排受理生效、无需重启——保存 → `~/.fenix/config.yaml` update.mirror → 下一次「一键更新」编排受理读配置 → 制品/sha256 下载 URL 前缀替换。
- **镜像实测与边界**（ghfast.top 推荐、社区镜像易死、无防篡改）见 `docs/help/runbooks/13-self-update.md`「配置 update.mirror 走大陆镜像」节，真相源不重复。

## 代码锚点

- 通道候选/墙钟/探测单源：`core/self_update.py`（normalize_mirror、download_channel_urls、DOWNLOAD_WALL_DEADLINE_S、_probe_mirror_url、UPDATE_MIRROR_DEFAULT）
- 用户级配置写面：`core/dashboard/data/config_admin.py`（write_config、write_update_mirror、_CONFIG_WRITE_LOCK）
- 下载源选择 UI：`core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx`
- 守卫测试：`tests/test_self_update.py`、`tests/test_dashboard_update_api.py`

## 溯源

- 2026-11-28 2026-11-28-update-mirror-source-select（spec/knowledge/_inbox/done/2026-11-28-update-mirror-source-select.md） — 新建本能力页：折叠下载源自选与缺省镜像通道实测结论（键存在性三态、写面空串键形态、config 写面同锁纪律、双通道候选单源、墙钟/干净截断两防线、check 镜像健康探测与告警语义）
