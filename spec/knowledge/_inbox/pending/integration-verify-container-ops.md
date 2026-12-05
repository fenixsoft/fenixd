# 集成验证容器工位运维要点（2026-12-05/06 夜间实战沉淀）

## 真凶与修复（rounds 12-21 全灭 → round 22 绿跑的完整根因链）

1. **被杀 create 泄漏 overlay 挂载 → 快照器遍历僵死**：kill 掉卡在 `Container … Creating` 的 create 链（compose/docker CLI 收 SIGKILL）后，dockerd 侧已建好的 overlay 挂载**无人卸载**，一夜累积 27+ 个孤儿挂载；此后所有大镜像 create 全部停在 `Creating`（内核侧 mount/拷贝路径被拖死，盘空闲也停）。**修复=`umount` 全部不属于运行中容器的 `/backup/docker/rootfs/overlayfs/<hash>`（27 个）后 create 立即恢复**。判据：`grep -c overlay /proc/self/mountinfo` 远大于 `docker ps -q | wc -l` 即有泄漏。杀 create 链后 MUST 随手清孤儿挂载。
2. **fat 基座 create 在 VM 竞争下真实耗时 7-13 分钟**（46GB 层 init 拷贝 + QEMU 抢盘），`Creating` 停 10 分钟量级属正常，别急着杀；预算链（CLI compose 2400s + SSH 600s、lane 3600s）就是为这个留的。
3. **slim 基座两独立问题**（镜像本体完好：export 见 20GB data.img + dockurr 结构）：①create-from 病态（与 1 的泄漏纠缠）；②匿名卷初始化未落地 / dockurr 判无已有安装 → 容器进全新装机模式（日志 "Downloading Windows…"）。层配方与 fat 完全一致（COPY tar + RUN untar）仍失败，非配方问题。处置=车道回退 fat（71c3e3882），slim 留档待 docker 升级/SSD。
4. **探测预算双 30s**（lane `PROBE_TIMEOUT_SECONDS=30` + dashboard `DESCRIBE_TIMEOUT_SECONDS=30`）——describe 串行 tcp_probe 不可达端点各 3s，5s 预算必秒败「工位未安装」（round 11/18 两翻车）。
5. **销毁预算 300s + 轮容器 stop_grace 30s**：round 6 实证 60s < 2m grace 会留活尸；修复后销毁实测 2.4s。

## create 慢 ≠ hang：先量再杀

- Docker 29.7.1（containerd snapshotter）每次 `docker create` 都要 prepareInitLayer——把整个镜像 rootfs 逐字节拷进新容器 init 层（fat 镜像 70GB≈46GB 层、slim 36GB），落在 `/backup/docker/rootfs/overlayfs/<hash>`。
- 与在跑的 Windows VM（QEMU 持续读盘）同挤一块 HDD（TOSHIBA DT01ACA1，data-root=/backup/docker）时，拷贝实测 7-12 分钟（`docker compose` 日志恒停 `Container … Creating` 属正常推进中）。
- 判真伪卡死三步：①看最新 rootfs/overlayfs 目录 du 增长率（增长=在拷）；②`/proc/diskstats` sdb in_flight 与 busy%；③`kill -USR1 <dockerd-pid>` 取 goroutine 栈（堵在 `image_snapshot.go:274 prepareInitLayer → mount/temp.go:57 WithTempMount` 即盘饥饿）。
- 预算链：CLI 内部 compose 2400s + SSH 600s；daemon 车道 3600s。杀进程前先核对这套预算是否真到期。

## dockerd 重启副作用清单

- `systemctl restart docker` 后：win-test/homeassistant 按 restart 策略自愈；**playgroup-windows（compose_windows 项目无 restart 策略）必须手动 `docker start playgroup-windows`**，否则工位探测全红、集成验证轮秒判「工位未安装」。
- dockerd 进程曾被卷污染（HTTPS_PROXY=127.0.0.1:20122）→ playgroup CLI `_compose` 已剥离全部代理 env；compose 文件带 `pull_policy: never`。
- dockerd 重启可清除「create 请求悬挂」类坏状态（一次实证），但治不了盘饥饿本身。

## 工位探测预算（两次翻车后定值）

- 车道侧：`core/integration_verify.py PROBE_TIMEOUT_SECONDS=30`；dashboard 侧：`core/dashboard/data/playgroup.py DESCRIBE_TIMEOUT_SECONDS=30`。
- describe 串行 tcp_probe 不可达端点各 3s（playgroup/endpoint.py:313），physical+img-verify 双不可达时 ~6s+，5s 预算必超时 → `installed:false` → 轮次 17ms 秒败（round 11/18 实证）。

## slim 烘焙链（已验证可产，暂不接入车道）

- 链路：uupdump（GET get.php?id=<uuid>&pack=en-us&edition=professional&autodl=2&updates=1&cleanup=1&netfx=1&esd=1，POST 不认）→ aria2 拉 WU 分片 → convert 出 4.1GB 官方 ISO → lean11 v0.3.0 `--mode lean`（保 servicing，OpenSSH 依赖 WU；`--ssh-key` 走 GitHub 下载会撞 37KB/s 限速）→ 3.0GiB lean11-slim-en.iso → dockurr custom.iso 装机 → bootstrap（OpenSSH+autologon+cua-driver）→ 快照 → `playgroup-windows-slim:4d533f555890`（36.2GB，直引导验证过 SSH）。
- 未接入原因（round 19 实证）：本机 containerd 下 create-from slim 病态（`docker create` 可挂 >4min）且烘焙盘被判为无安装、容器进全新装机模式（dockurr 日志 "Downloading Windows…"）。层配方与 fat 完全一致仍失败 → 与 daemon 状态/快照器纠缠，非配方问题。重接条件：docker 升级 / docker data-root 迁 SSD / 换 legacy graph driver。
- 失败轮记得 `docker rm -f <容器>` 停掉装机下载，随后 lane 会自动 `down -v` 收尸。

## 注册表与镜像事实

- registry 真实路径 = `~/.fenix-playgroup/registry.json`（PLAYGROUP_HOME 仅测试覆盖，lane 用 Path.home()），0600；repo 下不存在同目录。
- 镜像：`playgroup-windows:f73a5067d335`（70.3GB，现行车道基座）、`playgroup-windows-slim:4d533f555890`（36.2GB，闲置备用）、`win-vm-agent:local`（轻量 agent 工位）。容器名 `playgroup-windows` 属生产工位，任何 compose 项目禁止复用该名（slim-bake 已用独立名 slimbake-windows + `-p slimbake`）。
