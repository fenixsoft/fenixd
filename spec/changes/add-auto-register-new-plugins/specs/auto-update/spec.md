# auto-update

## MODIFIED Requirements

### Requirement: dsh-plugins 更新应用

一键更新 SHALL 同时更新 dsh-plugins：下载目标版本插件制品 zip 并 sha256 校验 → 解压为新版本目录 → 对本机各 CLI 可管理 dsh profile 中 link: 指向旧插件目录的 fenix 插件逐一重新注册指向新目录（保留 loopback-trust 等非 fenix 插件不动）→ 逐插件验证其 `exports` 指向文件存在 → **新发布插件自动注册**：对每个已含 ≥1 个 fenix link: 的非 desktop profile，把「新版本根有、该 profile 旧版本根没有」的插件逐个**串行**注册进该 profile（`dsh plugin --profile <P> add link:<新根>/<插件目录>`）并验证 exports——注册 MUST 使插件重启后可装载：bundle 型（插件 package.json 声明 `dsh.bundle`）由 add 自动维护依赖与 `dsh.profile.bundles` 数组；plain 型注册后 MUST 确保 profile `cordis.patch.yml` 顶层 `- insert:` 条目在场（容器键形态，已存在则跳过）。desktop profile 由编排内自动重建到新版本根的链接（v0.2.25 起；失败不阻断更新、下次更新重试），并按同一口径补新插件装配面：bundle 型追加 `dependencies` link 与 `dsh.profile.bundles` 数组条目，plain 型追加 `cordis.patch.yml` 顶层 `- insert:` 条目（各自已存在则跳过；bundle 型禁入 insert）。

新插件判定口径 MUST 为「相对该 profile 旧版本根为新」——旧根里有但用户从未注册的插件 MUST NOT 被注册（不借更新扩权）。单个新插件注册失败（如 `incompatible-version`、`already-installed`、exports 缺件）MUST 只记录进结果，不阻断更新、不触发回滚、不影响同 profile 其余插件的重注册结果。该 profile 的旧版本根缺失（无法判定新旧）MUST 跳过并在结果中注明。结果段 MUST 以 `new_plugins: {registered: [{profile, plugin, target}], failed: [{profile, plugin, error}]}` 透出，`detail` MUST 列出已注册的新插件并提示「需重启 dsh web / 完全退出桌面版（含托盘）后加载」。上轮在重注册后、新插件注册前中断的 profile，下轮 MUST 补注册其缺失的新插件且对已在 profile 中的插件零 remove/add churn。link: 目标位于框架根内的插件（源码/工作树形态安装）MUST NOT 参与独立插件更新——随框架换装一并就位并注明；插件新目录解压目标 MUST NOT 位于框架根内。插件目录更新后框架根目录名无关性不受影响。

#### Scenario: 插件重注册成功

- **WHEN** profile `fenix` 的依赖含 10 个 link: 指向 `dsh-plugins-v0.1.2` 的 fenix 插件且新版 v0.1.3 解压完成
- **THEN** 10 个插件的 link: 全部重注册指向 `dsh-plugins-v0.1.3`，各插件 `exports` 指向文件存在

#### Scenario: 非 fenix 插件保持不动

- **WHEN** profile 中还存在 link: 指向其他目录的插件（如 loopback-trust）
- **THEN** 该类插件依赖不被改写

#### Scenario: desktop profile 自动挂接

- **WHEN** 检测到 desktop profile 存在指向旧插件目录的 fenix 插件
- **THEN** 编排内自动重建 desktop 到新版本根的链接；挂接失败不阻断更新并在结果中注明下次更新自动重试

#### Scenario: 新发布插件自动注册

- **WHEN** v0.1.11 → v0.1.12，新版本根 `dsh-plugins-v0.1.12` 含 `fenix-dsh-pinned-tabs` 而旧根 `dsh-plugins-v0.1.11` 不含，profile `web` 的依赖含 10 个指向旧根的 fenix link:
- **THEN** 重注册完成后 `fenix-dsh-pinned-tabs` 被串行 `add` 进 profile `web`（link: 指向 `dsh-plugins-v0.1.12/fenix-dsh-pinned-tabs`），exports 验证通过，`new_plugins.registered` 含 `{profile: web, plugin: fenix-dsh-pinned-tabs, target: <新根>/fenix-dsh-pinned-tabs}`

#### Scenario: 旧根有但未注册的插件不借更新扩权

- **WHEN** 旧根含 `fenix-dsh-brand-fenix` 而 profile 从未注册它，且本次更新它仍在新根中
- **THEN** 本次更新不注册 `fenix-dsh-brand-fenix`（非新发布），profile 依赖不新增该条目

#### Scenario: 单个新插件注册失败不阻断更新

- **WHEN** `fenix-dsh-pinned-tabs` 的 `add` 因 `incompatible-version` 失败
- **THEN** 插件更新段整体 `success`，`new_plugins.failed` 含 `{profile, plugin, error}`，其余 10 个插件的重注册结果不受影响，旧根清理按既有保留判定执行

#### Scenario: 配置关闭自动注册

- **WHEN** 用户配置 `update.plugins.auto_register_new: false` 并触发一键更新
- **THEN** 不执行新插件注册步，重注册照常，`new_plugins` 段缺省且 `detail` 不出现新插件条目

#### Scenario: 中断后幂等补注册

- **WHEN** 上轮在重注册后、新插件注册前中断，本轮 profile `web` 已不落后（link 已指向新根）但缺 `fenix-dsh-pinned-tabs`
- **THEN** 本轮补注册 `fenix-dsh-pinned-tabs`，对已在 profile 中的 10 个插件不做 remove/add

#### Scenario: 旧根缺失不猜

- **WHEN** profile 的旧版本根目录已不存在
- **THEN** 不为该 profile 注册任何插件，`detail` 注明「旧版本根缺失，无法判定新发布插件」

#### Scenario: desktop 补新插件条目

- **WHEN** desktop profile 链接到新根且新根含 bundle 型 `fenix-dsh-pinned-tabs`（其 package.json 声明 `dsh.bundle`），而 desktop `package.json` 依赖与 `dsh.profile.bundles` 数组均无此插件
- **THEN** `dependencies` 追加 `link:<新根>/fenix-dsh-pinned-tabs`、`dsh.profile.bundles` 数组追加 `fenix-dsh-pinned-tabs`（按名去重），junction 走既有 pnpm 重建路径，重复执行不产生重复条目；plain 型新插件（未声明 `dsh.bundle`）改为追加 `cordis.patch.yml` 顶层 `- insert:` 条目（容器键形态），不进 bundles 数组

### Requirement: 更新配置面

用户级配置 SHALL 提供 `update:` 段：`enabled`（检查开关，默认开）、`interval_hours`（检查间隔，默认 24）、`mirror`（制品下载镜像前缀，可空）、`plugins.auto_register_new`（新发布插件自动注册开关，bool，默认 `true`；非布尔或非法值回退缺省，与既有键同口径）。配置变更对下一次检查/应用生效；关闭检查开关后 daemon 不再自动检查，但 dashboard 手动「立即检查」仍可用。

#### Scenario: 关闭自动检查

- **WHEN** 用户配置 `update.enabled: false`
- **THEN** daemon 周期检查不再触发，dashboard 手动检查入口仍可用

#### Scenario: 自定义镜像下载

- **WHEN** 用户配置了 `update.mirror` 前缀且触发更新下载
- **THEN** 制品下载 URL 走镜像前缀，sha256 校验口径不变

#### Scenario: 关闭新插件自动注册

- **WHEN** 用户配置 `update.plugins.auto_register_new: false` 并触发一键更新
- **THEN** 新发布插件不注册，其余更新流程不变

#### Scenario: 非布尔值回退缺省

- **WHEN** `update.plugins.auto_register_new` 为字符串 `"no"` 或键缺省
- **THEN** 按缺省 `true` 处理，配置读取不报错
