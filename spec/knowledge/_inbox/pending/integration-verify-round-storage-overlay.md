# 集成验证轮次工位：金盘 + overlay 直引导（启动耗时归因与现行存储形态）

## 背景

用户反馈「playgroup 启动 win 镜像需要好几分钟」。2026-12-11 在 SPEC
`evo-code-fix-wave-precommit-gate` 上再触发一轮集成验证（round 28）并全程采样
（docker events、5s 粒度的卷增长/磁盘 IO/SSH 横幅），定位启动耗时的去向；随后用
PoC 与真机轮次验证替代方案。同期用户追问「为什么没在用 slim」，顺带查清了 slim
2026-12-06 被回退的根因与现存资产。

## 结论（当前事实）

- **轮次启动耗时的主体是整盘播种，不是 Windows 引导。** 派生镜像继承
  dockurr/windows 的 `VOLUME /storage`，每次 `docker create` 都把镜像内整块
  `data.img`（32GiB）逐字节拷进新匿名卷：docker events 显示 `volume create →
  container create` 之间 865s（其中 750s 被并发的第二份拷贝污染），干净段实测
  147–186 MB/s；Windows 引导到 SSH 横幅只占 ~16s（guest `LastBootUpTime` 到横幅
  ~10s，非混合启动）。历史 12 个成功轮次的 `playgroup create` 为 470–830s
  （中位 587s）。
- **两份播种拷贝并发会相互拖塌**：单份 186 MB/s → 各 ~20 MB/s（合计降到 1/5），
  期间 MemFree≈0.5GB、kswapd 活跃（疑为 page cache/脏页节流放大，未进一步定界）。
- **现行轮次存储形态 = 只读 qcow2 金盘 + 每轮 overlay + bind mount。**
  `~/.fenix-playgroup/gold/<来源 sha256 前 12 位>/` 下是 `gold.qcow2`
  （`qemu-img convert -f raw -O qcow2 -S 4k`，0444）+ dockur `windows.*` 状态文件
  + `gold.json`，`gold/current` 软链激活；每轮 `rounds/<端点>/data.qcow2` 是
  backing 指向金盘的 overlay，经 `compose/iv-round.yml` bind mount 到 `/storage`
  （显式 bind mount 抑制匿名卷与播种），金盘目录以同名绝对路径只读挂进容器。
  `destroy` 随轮清 overlay 目录，`prune` 对「无同名容器且超龄」的 overlay 目录兜底。
- **实测收益**：PoC `docker run -d` 0.67s → SSH 横幅 18.2s（overlay 创建 0.011s，
  引导后 overlay 仅增长 291MB）。金盘一次性转换 296s（fat 32GiB 盘，落盘
  15.5GiB）。
- **车道运行时基座 = `dockurr/windows:latest`**（688MB，只提供 dockur/QEMU；
  `pull_policy: never`），不再使用 70GB 的 `playgroup-windows:<tag>`。Fenix Harness 车道
  契约不变（仍只调 `create/destroy/describe`，ADR-392）。
- **slim 以金盘形态接入**：来源是 `build-slim/storage.tar.gz`（20GiB 盘，摘要
  4d533f555890），`make gold` 即可，无需重建 docker 镜像。
- **dockur 已装机标记是硬规则**：`skipInstall` 只有在 `windows.boot` 与
  `data.img` 同在时才跳过装机；`markWindowsBooted` 在确认从硬盘引导后才
  `touch windows.boot` 并删 `setup.img`（残留的 `setup.img` 会被 `addMedia` 当
  USB 介质挂载）。快照缺标记 → dockur 备份旧盘重装（日志 "Downloading Windows…"）。
  这是 slim 2026-12-06「被判无已有安装」的根因（fat 快照带标记、slim 快照没带）。
  `Dockerfile.bake` 与 `playgroup gold` 均做规范化（补 `windows.boot`、丢弃
  `setup.img`）。
- **护栏**：轮次 create 段（overlay 准备 → compose up → SSH 就绪）由跨进程
  `flock`（`~/.fenix-playgroup/.create.lock`）串行化，PSI `/proc/pressure/io`
  `some avg10` ≥ 30 时最多等 60s 再引导；环境变量 `PLAYGROUP_CREATE_LOCK_TIMEOUT`
  （900）/ `PLAYGROUP_IO_PRESSURE_THRESHOLD`（30）/ `PLAYGROUP_IO_PRESSURE_WAIT`（60）。
  车道 create 子进程超时须 ≥ 锁等待 + IO 等待 + compose 2400 + SSH 600 = 3960
  （现 4200，有哨兵测试）。
- **触发探测瘦身**：车道 `describe_workstation` 走 `describe --shallow`（只读
  registry、零探测）；CLI 深探测改为并行。round 28 实测每次触发在探测上白付
  ~8s（不可达端点各 3s 超时）。
- **台账计时字段**：轮次记录新增 `requested_at`（触发信号受理时刻，自动轮为
  None）与 `phase_at`（`creating`/`agent` 进入时刻），`phase_at.agent −
  phase_at.creating` 即轮次启动耗时。

- **详情 ETag 必须覆盖本 SPEC 的集成验证台账**：`/api/specs/<spec>` 的签名
  `spec_detail_signature` 现并入 `.fenix/iv/<spec>/` 文件树（仅本 spec）。此前签名不含台账，
  watcher 虽对台账变化广播 refresh，页面带旧 ETag 重拉恒 304，时间轴停在旧 phase——
  工位就绪后内嵌 VNC 迟迟不出（Playwright 实测：refresh 每 2s 到达，240s 内重拉全是 304）。
- **用户终止让位于会话失败判定**：终止已请求（`_stop_requested`）时会话被收割返回的
  `outcome=error` 不再记「agent 会话调用失败」，而由 `_do_stop` 落 stopped。
- **UI 实测口径**（2026-12-11，SPEC evo-code-fix-wave-precommit-gate 第 30–33 轮）：点击
  「触发集成验证」→ 工位就绪（台账 `phase_at.agent`）11.3–13.8s；→ 时间轴内嵌 VNC 显示
  Windows 桌面 14.6–15.9s（修复后），其中时间轴刷新 ~0.7–0.9s、noVNC 握手与首帧 ~1.0–1.2s。
  dashboard 为 hash 路由，自动化须走 `/#/projects/<project>/<spec>`。

## 证据

- round 28 台账：`.fenix/iv/evo-code-fix-wave-precommit-gate/28.json`；采样原始
  数据与报告在 fenixd-playgroup `.history/iv-timing/`（`REPORT.md`、
  `events.jsonl`、`sampler.jsonl`、`volumes.log`）。
- docker events（round 28，UTC）：`volume create 00:54:15.03` → `container create
  01:08:40.68` → `container start 01:08:41.04`；首个 SSH 横幅样本 01:08:59.49
  （前一样本 01:08:53.41 无横幅）；guest `LastBootUpTime=01:08:50`。
- PoC：金盘 `qemu-img convert` 295.8s / 15.5GiB；overlay `qemu-img create` 0.011s；
  `docker run -d` 0.67s；SSH 横幅 18.2s；overlay 引导后 291MB；凭据登录可用。
- dockur 源码（容器内 `/run/`）：`install.sh` `skipInstall`（`[ -f "$boot" ] &&
  hasData && return 0`）、`power.sh` `markWindowsBooted`（`touch windows.boot`、
  `rm -f setup.img`）、`disk.sh` `addMedia "/setup.img"`。
- slim 烘焙包清单：`data.img`(21474836480) + `windows.base/mac/rom/vars/ver` +
  `setup.img`(67108864)，**无 `windows.boot`**；fat 包有 `windows.boot`(0 字节)、
  无 `setup.img`。
- 提交：Fenix Harness `core/integration_verify.py`（shallow 探测、运行时基座、
  `phase_at`/`requested_at`、超时预算）；fenixd-playgroup `playgroup/gold.py`、
  `playgroup/cli.py`（`gold` 子命令、overlay create/destroy/prune、串行锁、IO
  预检、`describe --shallow`、并行探测）、`compose/iv-round.yml`、`Dockerfile.bake`。
- 计划：`docs/superpowers/plans/2026-12-11-playgroup-overlay-round-storage.md`。
- UI 计时原始数据：fenixd-playgroup `.history/iv-ui-timing/`（`REPORT.md`、`run{1..4}-result.json`、
  各里程碑截图、`ui_timing.py` / `ui_timing2.py`）。
- 修复提交：Fenix Harness `4e1465866`（ETag 覆盖 IV 台账）、`267ad043e`（终止竞态）。
