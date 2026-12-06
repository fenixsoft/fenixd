# 集成验证容器工位运维要点（2026-12-05/06 夜间实战沉淀；2026-12-06 迁移 NVMe 后更新）

## data-root 已迁 NVMe（2026-12-06）

- 新盘 `/dev/nvme1n1`（476.9G SSD K2）ext4 挂载 `/mnt/docker-nvme`（fstab by-UUID e67760bf…，nofail）。SMART 全零（percentage_used=0%，media_errors=0，全新盘）；fio 实测顺序写 2262MB/s / 读 2508MB/s / 4K 随机 ~12K IOPS（psync QD1）。
- 迁移流程（可复用）：`systemctl stop docker.socket docker.service` → `rsync -aHAX /backup/docker/ /mnt/docker-nvme/docker/` → `/etc/docker/daemon.json` data-root 改新路径 → start → `docker info` 验 Root Dir → 镜像/卷/容器点验 → **手动 `docker start playgroup-windows`** → 验 `playgroup exec win11 -- hostname`。
- 迁移前清理（570GB 死重）：39 个孤儿匿名卷（历史轮 32GB 级播种盘，`down -v` 修复前的泄漏存量）+ slim 镜像（36.2GB，已判死，重产走烘焙链）。**判据：docker volume ls -q 里 64 位 hex 名=匿名卷；命名卷（compose_windows-storage）保留**。registry endpoints 是 LIST（prune 脚本按 dict 写会漏删）。
- NVMe 上 fat 镜像 create 实测 3m04s/3m10s（prepareInitLayer 46GB 拷贝 ~250MB/s 有效速率，元数据主导，非裸盘 seq）——对比 HDD 7-13 分钟约 2.5-4× 提升；steady-state create 仍有 ~3 分钟成本，预算链继续适用。

## 真凶与修复（rounds 12-21 全灭 → round 22 绿跑的完整根因链）

1. **被杀 create 泄漏 overlay 挂载 → 快照器遍历僵死**：kill 掉卡在 `Container … Creating` 的 create 链（compose/docker CLI 收 SIGKILL）后，dockerd 侧已建好的 overlay 挂载**无人卸载**，一夜累积 27+ 个孤儿挂载；此后所有大镜像 create 全部停在 `Creating`（内核侧 mount/拷贝路径被拖死，盘空闲也停）。**修复=`umount` 全部不属于运行中容器的 `/backup/docker/rootfs/overlayfs/<hash>`（27 个）后 create 立即恢复**。判据：`grep -c overlay /proc/self/mountinfo` 远大于 `docker ps -q | wc -l` 即有泄漏。杀 create 链后 MUST 随手清孤儿挂载。
2. **fat 基座 create 在 VM 竞争下真实耗时 7-13 分钟**（46GB 层 init 拷贝 + QEMU 抢盘），`Creating` 停 10 分钟量级属正常，别急着杀；预算链（CLI compose 2400s + SSH 600s、lane 3600s）就是为这个留的。
3. **slim 基座两独立问题**（镜像本体完好：export 见 20GB data.img + dockurr 结构）：①create-from 病态（与 1 的泄漏纠缠）；②匿名卷初始化未落地 / dockurr 判无已有安装 → 容器进全新装机模式（日志 "Downloading Windows…"）。层配方与 fat 完全一致（COPY tar + RUN untar）仍失败，非配方问题。处置=车道回退 fat（71c3e3882），slim 留档待 docker 升级/SSD。
4. **探测预算双 30s**（lane `PROBE_TIMEOUT_SECONDS=30` + dashboard `DESCRIBE_TIMEOUT_SECONDS=30`）——describe 串行 tcp_probe 不可达端点各 3s，5s 预算必秒败「工位未安装」（round 11/18 两翻车）。
5. **销毁预算 300s + 轮容器 stop_grace 30s**：round 6 实证 60s < 2m grace 会留活尸；修复后销毁实测 2.4s。

## create 慢 ≠ hang：先量再杀

- Docker 29.7.1（containerd snapshotter）每次 `docker create` 都要 prepareInitLayer——把整个镜像 rootfs 逐字节拷进新容器 init 层（fat 镜像 70GB≈46GB 层），落在 `<data-root>/rootfs/overlayfs/<hash>`（现=data-root 已迁 `/mnt/docker-nvme/docker`；历史实测曾在 HDD /backup/docker 上）。
- 旧测（HDD data-root 时代，2026-12-05/06 夜）：与在跑的 Windows VM 同挤一块 HDD 时拷贝 7-12 分钟；迁 NVMe 后同操作 3 分钟量级（2.5-4× 提升），`Container … Creating` 停留属正常推进中。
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
- 未接入原因（round 19 实证）：本机 containerd 下 create-from slim 病态（`docker create` 可挂 >4min）且烘焙盘被判为无安装、容器进全新装机模式（dockurr 日志 "Downloading Windows…"）。层配方与 fat 完全一致仍失败 → 与 daemon 状态/快照器纠缠，非配方问题。重接条件：docker 升级 / docker data-root 迁 SSD（**2026-12-06 已满足，待重产镜像重测**）/ 换 legacy graph driver。镜像本体已在迁移清理中删除（36.2GB），重产走上方烘焙链（ISO 仍在 /backup/iso/lean11-slim-en.iso）。
- 失败轮记得 `docker rm -f <容器>` 停掉装机下载，随后 lane 会自动 `down -v` 收尸。

## 孤儿自动销毁机制（2026-12-06 用户指令机制化）

- 背景：`down -v` 修复只堵住"正常销毁"路径；迁移前清点实测 **39 个孤儿匿名卷 ≈570GB**（被杀 create 链的未注册容器、daemon 重启中断轮的半途资源、down 失败半途的 32GB 级播种盘三类来源仍会漏）→ 机制化自动收尸。
- **playgroup `prune` 子命令**（fenixd-playgroup playgroup/cli.py）：docker 真值清扫 `iv-` 前缀命名空间——①compose 项目无 running 容器且最老容器超龄 → `down -v --remove-orphans`；②复查容器面后无容器可归的 `iv-*` 匿名卷（按 `com.docker.compose.project` label 判归属+CreatedAt 判龄）→ `volume rm`；③registry `iv-*` 端点无同名容器（down 后复查行集）→ `Registry().remove`。护栏：任一容器 running 的项目跳过（活跃轮）、`--max-age`（缺省 3600s=轮预算上限，秒龄新建轮不被并发误杀）、`--dry-run` 只列不动；JSON summary 输出，errors 非空 rc=1。注意 registry `endpoints` 是 LIST、load() 返回 Endpoint 对象（dict/getattr 双兼容已内置）。
- **fenixd 车道接线**（core/integration_verify.py `IntegrationVerifyLane._prune_orphans_async`）：后台 daemon 线程跑 `python -m playgroup prune --max-age 3600`（cwd=repo，timeout 600s），两个触发点——`startup_reconcile`（daemon 启动收敛后）与 `start_round`（每次触发轮时，覆盖长驻 daemon 两次重启之间的积累）。best-effort：失败仅 warning 日志不阻断车道。
- 手动兜底：`python3 -m playgroup prune --dry-run` 先看清单再真跑。

## 注册表与镜像事实

- registry 真实路径 = `~/.fenix-playgroup/registry.json`（PLAYGROUP_HOME 仅测试覆盖，lane 用 Path.home()），0600；repo 下不存在同目录。
- 镜像：`playgroup-windows:f73a5067d335`（70.3GB，现行车道基座）、`playgroup-windows-slim:4d533f555890`（36.2GB，闲置备用）、`win-vm-agent:local`（轻量 agent 工位）。容器名 `playgroup-windows` 属生产工位，任何 compose 项目禁止复用该名（slim-bake 已用独立名 slimbake-windows + `-p slimbake`）。
