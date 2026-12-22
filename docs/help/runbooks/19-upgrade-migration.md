# 升级与迁移

> 最后更新：2026-12-21 ｜ 适用版本：≥ v0.2.31

本篇给出 Fenix Harness 版本升级、配置与数据迁移、破坏性变更应对与回退各自的操作序列。初装流程见仓库 `docs/install.md`（部署手册）；更新失败的现象级排查见[自动更新排障](13-self-update.md)（本篇聚焦动作序列，那篇聚焦失败原因）。

## 升级路径速查

| 你的形态 | 升级方式 | 入口 |
| --- | --- | --- |
| 制品形态（框架根有 `VERSION` 文件） | 自动更新引擎：周期检查 → 一键应用 | Dashboard「自动更新」页签 / `bin/fenix_update.py` |
| 源码形态（git clone） | 手动 `git pull` | 框架目录命令行 |

形态判定：`read_framework_version` 读框架根 `VERSION` 文件，缺失/不可读即源码形态：「自动更新」页签会显示形态标识，源码形态不出现一键更新按钮。

## 制品形态升级

### 1. 检查（自动，无需操作）

daemon 挂载低频周期检查（默认每 24 小时一次、启动后约 5 分钟首检）：读本地 `VERSION` 并查询 GitHub `releases/latest`（匿名直查；私库回退本机 gh CLI / git credential 凭证，只读使用、不落盘 token）。结果持久化在 `~/.fenix/update/status.json`（多项目 daemon 幂等共享）；检查失败静默留存原因并按指数退避重试（1h/2h/4h…封顶），不告警轰炸。

### 2. 提示与确认（人工半步）

Dashboard 配置页「自动更新」页签展示当前/远端版本与最近检查时刻；存在更新时出现「一键更新」按钮，**点击并二次确认后才执行**。

### 3. 应用（一键编排）

点击后框架执行以下编排（进度落 `status.json` 的 `apply` 段，审计落 `audits.jsonl`）：

1. 下载 Release 制品 + sha256 强校验 → 解压到框架同级 staging → 按制品完整性清单断言。
2. 存在在飞 run 时拒绝执行（等 run 完成再试）。
3. 停全部服务化进程（各项目 daemon unit + dashboard unit）。
4. 旧框架目录保留为同级 `fenix-harness.old-<时间戳>` 回滚副本。
5. staging 原位就位（**框架根路径不变**，既有项目 `.fenix/` 骨架与 skills 软链全部继续有效）。
6. 按逆序拉起全部服务。

dsh-plugins 也会同步更新。新版解压到旧插件目录同级，各 CLI 可管理 profile 中指向旧目录的 fenix 插件自动重注册（非 fenix 插件零触碰）；随后执行新发布插件自动注册：把「新版本根有、该 profile 旧版本根没有」的插件逐个注册进每个已启用 fenix 插件的 profile。判定只相对该 profile 自己的旧版本根，旧根里已有但从未注册的插件保持不装；单个插件注册失败（常见为与本机 dsh 版本门冲突）只记录在结果里，不阻断更新。desktop profile 的新插件装配面由挂接流程同步补齐（见下文 desktop 小节）。

注册结果落在 `status.json` 的 `apply.plugins.new_plugins` 段（`registered` 列出已注册的插件与目标目录，`failed` 列出失败原因），更新完成提示里也会列出已注册的新插件。新插件要**重启后加载**：dsh web 重启进程，桌面版完全退出（含托盘）再启动。不想要自动注册时在配置里设 `update.plugins.auto_register_new: false`（见[配置参考](../reference/09-config.md#update自动更新)）。

### CLI 用法（无 Dashboard 的部署）

```bash
cd <框架根>
python3 bin/fenix_update.py check    # 同步检查并回写状态（0=有更新/成功，1=已是最新，2=失败）
python3 bin/fenix_update.py apply    # 触发一键更新（分离编排进程，受理即返）
python3 bin/fenix_update.py status   # 查看状态摘要（--json 输出完整状态）
```

## 源码形态升级

```bash
cd <框架根> && git pull && python3 install.sh   # 依赖变化时重跑安装（幂等）
```

源码形态不参与自动更新。升级前建议确认工作区干净（有本地改动先提交或暂存），升级后重启项目 daemon 与 dashboard 生效。

## 数据与配置迁移

升级（换装）对数据的处理原则是**「原地保留、零迁移」**，没有数据搬迁步骤：

| 数据 | 位置 | 换装行为 |
| --- | --- | --- |
| 项目运行时面 | 各项目 `<根>/.fenix/` | **零改写**（框架根路径不变，骨架与软链继续有效） |
| 用户级配置 | `~/.fenix/config.yaml` | **零改写**（含 Provider apikey、update 段） |
| 更新状态与审计 | `~/.fenix/update/` | 跨版本累积（`~/.fenix/` 不随框架目录换装迁移） |
| dsh 插件 | 旧插件目录同级新版 + profile link 重注册 + 新发布插件自动注册 | 非 fenix 插件零触碰 |
| 回滚副本 | `<框架根同级>/fenix-harness.old-<时间戳>` | 仅保留一代 |

**跨版本语义变化不自动迁移配置**：`.fenix/config.yaml` 中已废弃或更名的键按各版本配置加载行为处理（未知键忽略或校验报错，以版本内行为为准）；升级后第一次启动时看 daemon 日志的配置告警行，按[配置参考](../reference/09-config.md)校正。破坏性变更的具体条目随版本发布说明走，本篇不维护逐版本清单。

## 破坏性变更应对

### 版本门冲突（peerDependencies）

更新后若新插件与已装 dsh 版本门冲突，插件挂载失败会透出在更新结果中，**不做自动放行**，按指引显式接受风险后重装：

```bash
dsh plugin --profile <P> allow-version <pkg>@<version> --dsh-version <已装dsh版本> --accept-risk
```

### desktop profile（dsh 桌面版）

桌面版的 `desktop` profile 由 Electron 应用专属管理，`dsh plugin` 对它硬性拒绝。更新编排会自动完成 desktop 挂接：把指向旧插件目录的 link 重写到新版根，按同一新发布插件判定补齐它的依赖与装载条目，`pnpm install` 重建链接并逐插件校验 exports；挂接失败不阻断更新，结果里注明下次更新自动重试，更新页也保留**一键挂接按钮**供手动重试（非 fenix 插件零触碰；旧版本根按保留判定处理）。挂接或补条目完成后**完全退出桌面版（含托盘）再启动**加载。

### 框架版本与项目状态兼容

升级后旧项目 `.fenix/STATE.md` 与运行时文件按「向后兼容读取」处理；升级前有在飞 run 的，自动更新会拒绝执行（preflight），**不需要也不应该手工清状态来迁就升级**。

## 回退

### 自动回滚

编排内建失败回滚：下载校验、staging 断言等阶段失败时自动清理 staging 并保持旧版不动（`status.json` 留原因）。

### 手动回退（换装成功后异常）

每次成功换装保留一代回滚副本（`fenix-harness.old-<时间戳>`）。更新后出现异常需要立即回退时：

```bash
# 1. 停服务（systemd 系统级承载实例；unit 名按 systemctl list-unit-files 'fenix-harness-*' 实查）
systemctl stop 'fenix-harness-*.service' fenix-dashboard.service
# 2. 换回旧版目录（当前框架根挪到一边，回滚副本改回原名，路径必须不变）
mv <框架根> <框架根>.update-failed-手工
mv <框架根同级的 fenix-harness.old-<时间戳>> <框架根>
# 3. 拉回服务
systemctl start 'fenix-harness-*.service' fenix-dashboard.service
```

回退后若需要再次升级，先解决导致回退的问题（见[自动更新排障](13-self-update.md)）再重试。

## 相关文档

- 部署手册 `docs/install.md` §12「更新与版本演进」为升级机制的原初描述（工作方式与配置键）
- [自动更新排障](13-self-update.md) — status.json 字段解读、常见失败原因（限流/私库凭证/Windows 占用/在飞 run 拒绝）、更新中断后半换装态的人工恢复、救援 agent
- [故障排查](12-faq.md) — 升级相关的运行面问题（daemon 重启断档、重启排水窗口）
- [配置参考 · update](../reference/09-config.md#update自动更新) — `update.enabled / interval_hours / mirror / plugins.auto_register_new` 配置键
- [安全与隐私](../guides/17-safety-privacy.md) — 更新检查的数据边界（匿名查询、凭证只读使用）
