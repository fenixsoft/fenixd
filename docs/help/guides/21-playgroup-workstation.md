# Windows 测试工位

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本页介绍 playgroup 工位的探测方式、agent 与 Dashboard 对工位的消费方式、集成验证轮的容器语义，以及安装注册与远程访问实况的方法。

playgroup 是**可选独立安装**的 Windows 测试工位项目，独立仓库为 fenixd-playgroup。它把容器化工位与物理机端点统一到同一 CLI 操作面 `python3 -m playgroup ...`，供 agent 执行远程命令、驱动桌面状态。Fenix 框架对它是**只读消费、零硬依赖**；没装 playgroup 的机器上，框架核心功能完全不受影响，Dashboard 不显示工位面板，agent 技能自动回退基线车道。

```mermaid
flowchart LR
    A[agent / Dashboard] --> B{探测双面}
    B -- registry 缺失<br/>或 describe 失败 --> F[未安装语义]
    F --> G[面板整块隐藏<br/>agent 回退 win-vm 基线车道]
    B -- 两面同时命中 --> C[统一 CLI 消费<br/>exec / drive / describe]
    C --> H[JSONL 操作留痕<br/>面板时间线可见]
```

## 工位探测

框架用**双面探测**判定 playgroup 是否可用，两面同时命中才视为已安装。**manifest 面**检查 `~/.fenix-playgroup/registry.json` 是否存在且可解析；**活性面**则在 fenixd-playgroup 仓目录下执行 `python3 -m playgroup describe --json`，看它能否在 5 秒窗口内返回 `"installed": true`。

任一面未命中，无论是文件缺失或损坏、子进程超时，还是返回 `installed: false`，一律按「未安装」处理。此时 Dashboard 的工位面板**整块隐藏**，不报错也不留空壳，agent 技能**回退基线车道**。探测结果缓存 60 秒，不会每次刷新都拉起子进程。

## Agent 消费工位

安装框架后，agent 侧会有 `fenix-playgroup` 技能，位于 `skills/fenix-playgroup/`，随 install.sh 软链分发。它是**探测式可选技能**：命中工位则经统一 CLI 操作，未命中则静默回退 win-vm 基线车道继续任务，不报错终止。

统一 CLI 接口如下，命令均在 fenixd-playgroup 仓目录下执行。

| 命令 | 用途 | 示例 |
|------|------|------|
| `describe --json` | 探测：manifest + 端点健康活性 | `python3 -m playgroup describe --json` |
| `exec <端点> -- <命令>` | SSH/PowerShell 文本通道（无截图） | `python3 -m playgroup exec win11 -- hostname` |
| `drive <端点> -- <工具> [k=v ...]` | MCP over SSH 结构化通道（桌面状态、点击等） | `python3 -m playgroup drive win11 -- get_desktop_state` |
| `push <端点> --local <宿主文件> --remote <路径>` | 文件投递（SFTP + sha256 校验） | `python3 -m playgroup push win11 --local ./repo.tar --remote C:/iv/repo.tar` |
| `kit install <端点> [--visible]` | 工位 Python 运行时幂等离线安装（Python embeddable + pytest 等）；`--visible` 让安装过程进桌面可见窗口 | `python3 -m playgroup kit install win11 --visible`（之后用 `C:/playgroup/py/python.exe`） |
| `run-visible <端点> --script <宿主 .ps1> [--keep]` | 工位桌面可见窗口执行脚本，同步返回输出与退出码；`--keep` 让窗口留到工位销毁（一次性工位） | `python3 -m playgroup run-visible win11 --script ./step.ps1 --keep` |

`push` / `kit` / `run-visible` 需要较新版本的 fenixd-playgroup。旧版本上这些命令不存在时，agent 的脚本改经 `exec` 同步执行，把输出重定向到工位文件后读回；投递与运行时退回最小替代路径，并在判词 note 中留痕。`run-visible` 存在的原因在于 `exec` 经 Windows OpenSSH 服务执行，其中起的进程在 Session 0，Dashboard 内嵌的 VNC 桌面属于交互会话，看不到这些进程，且 SSH 会话结束即被杀。

以下纪律约定由 skill 与 agent 共同遵守。

- **drive 默认无截图**，`--text-only` 语义已内建为缺省：产出无障碍树文本，不采视觉帧；确需视觉输出才显式加 `--allow-visual`，该调用会被日志记录。
- **`--dump-dir` 留痕**：诊断类调用显式加 `--dump-dir <目录>`，按调用落盘原始 MCP 请求/响应与无障碍树原文，便于事后核查。
- **只读优先**：describe / get_desktop_state / 只读文本命令等观察类操作优先于变更类操作。
- 每次操作自动留痕于 `~/.fenix-playgroup/logs/<端点>.jsonl`，Dashboard 面板的时间线即读它，用户在 GUI 中能看到 agent 对工位做了什么。

## 工位形态

fenixd-playgroup 可提供的工位形态见下表。`describe --json` 的端点条目用 `flavor` 字段标明形态，缺字段时按 `windows` 处理；顶层 `capabilities` 上报 `windows_ssh` / `linux_ssh` / `android` / `terminal` 能力键。**先按 `flavor` 选命令面，不支持的命令不要盲试**：

| flavor | 命令面 | 边界与替代路径 |
| --- | --- | --- |
| `windows` | `exec`（PowerShell）/ `drive` / `push` / `kit` / `run-visible` | 无 |
| `windows-ssh` | `exec`（PowerShell）/ `push` | 无桌面：`drive` / `run-visible` 不可用；桌面类场景改用 `exec` 完成可命令化部分，不可执行的如实判词 |
| `linux-ssh` | `exec`（bash，工作目录 `/workspace`，自带 python3）/ `push` / `kit`（快速路径） | 无桌面：`drive` / `run-visible` 不可用 |
| `android` | `exec`（经 adb shell）/ `playgroup adb <端点> -- <子命令>` / `push` | 无 `drive` / `run-visible` / `kit`：装 APK、`input`、`uiautomator` 等一律经 `playgroup adb` 透传 |

集成验证轮按形态建容器。`windows` 形态分配 SSH / viewer / RDP 端口，`windows-ssh` 与 `linux-ssh` 仅分配 SSH 端口，`android` 分配 adb 与 viewer 端口。形态可用性由 `capabilities` 门控，未上报新能力键的旧版 playgroup 等价于仅 `windows` 可用。

轮次形态来源的优先级为：触发请求显式携带的 `flavor`，即详情页或轮次弹窗选择器选中的值，高于配置 `iv.flavor`，后者高于 `windows`。配置键示例如下，写在项目级 `.fenix/config.yaml`：

```yaml
iv:
  flavor: linux-ssh   # windows（缺省）/ windows-ssh / linux-ssh / android
```

自动追加轮只取配置值；配置了未就绪形态时，轮次以 infra 失败落账，原因为工位形态未就绪，不建容器也不重试。手动触发非法形态返回 400；形态合法但未就绪时，前端提示「该工位形态未就绪」且不发起轮次。

## 在 Dashboard 观察工位

工位观察的入口在 SPEC 详情页。运行时间轴的集成验证节点与轮次弹窗承载节点形态和实况弹出窗口，并展示场景清单与 JSONL 日志尾读；实况弹出窗口按形态分为桌面、Android 画面与只读终端。详见 [Dashboard 操作手册](08-dashboard.md)。支撑这些视图的只读接口包括 viewer 同源反代 `/api/playgroup/viewer/<端点>/`，它只转发 registry 登记地址；`/api/playgroup/summary` 的端点白名单含 `flavor` / `viewer_kind` / `terminal_available`；`/api/playgroup/logs/<端点>` 提供日志尾读。

未安装 playgroup 的机器上，集成验证入口只给出未安装提示，不发起轮次，也不会产生 5xx。工位侧任何故障都不会影响页面其余区块。

## 集成验证的容器消费语义

集成验证轮是 fenixd 对工位的**生命周期型消费**，与上文 agent 会话的一次性 exec/drive 消费不同。每个集成验证轮独占自己的容器工位，期望端点名形如 `iv-<spec>-<轮次>`；CLI 暂不支持自定义 id 时，以轮次台账的「轮↔实际端点」映射为准。多 SPEC 的集成验证轮并行进行，容器互不共享。

镜像 `VOLUME /storage` 让每轮容器获得全新匿名卷，内容复制秒级完成；真正的慢点在冷机首次 create 时对约 30GB 镜像层的解包，可达 30 分钟且没有进度事件，见 README「镜像跨机部署」第 3 条。解包完成后 create 秒级完成。请勿在解包中途销毁容器，否则缓存不完整、每轮都冷启动；孤儿匿名卷可用 `docker volume prune` 回收。

轮次进入终态后，无论通过、失败还是已终止，系统都会对该轮容器执行 `playgroup destroy` 并确认 registry 端点移除。daemon 崩溃重启后的巡检会把 registry 中 `iv-` 前缀且无活跃轮对应的孤儿端点标记销毁。

同时执行的轮数受 `iv.max_parallel` 配置上限约束，缺省 2；超出的轮次排队等待，以防多容器内存叠加失控。playgroup 未安装的机器上发起轮次会立即以 infra 失败落账，原因为工位未安装，不创建容器，也不重试或告警；fenix 核心与其余车道零感知，测试套件在无 playgroup 机器上全绿。

## 安装与注册

fenixd-playgroup 是独立项目，安装步骤见其自身文档。完成安装后，回到本框架一侧只需注册 agent 技能软链，方式如下。

```bash
# 方式一（推荐）：重跑框架 install.sh，skills/ 下全部技能统一软链
./install.sh

# 方式二：人工注册单条软链
ln -sfn /root/fenixd/skills/fenix-playgroup ~/.claude/skills/fenix-playgroup
readlink ~/.claude/skills/fenix-playgroup   # 校验指向正确
```

注册后新开的 agent 会话即可加载 fenix-playgroup 技能。若软链已存在但指向异常，用上面的 `ln -sfn` 原子重指即可，该操作幂等。

Dashboard 面板需要重启 dashboard 进程才生效，新路由与前端产物随重启加载。

## 远程访问实况

viewer 端口绑定在 `127.0.0.1` 的 8006/8007/8009 系端口上，本机浏览器直连可达。远程用户经 frp 隧道访问 8787 端口的 Dashboard 时，实况画面走**同源反向代理**，不需要为 viewer 端口单独开隧道。仅当反向代理的 WebSocket 透传在特定部署形态下受阻，表现为面板实况黑屏、浏览器控制台报 WebSocket 连接失败时，回退方案是为 viewer 端口加 frp 透传，例如把 8007 透传到本机 8007；此时实况直连 viewer 端口，其余面板功能不受影响。

## 凭据与安全纪律

- 工位凭据，例如 SSH 密码，只存在于 fenixd-playgroup 仓的 gitignored `.env` 文件中，权限为 0600，由其 CLI 自行读取；框架侧不存储、不透传任何凭据。
- Dashboard 的工位 API 是**只读白名单载荷**，端点的 SSH 地址、用户名与凭据引用不会出现在任何 API 响应中。
- 数据落盘敏感面的一般纪律见[安全与隐私](17-safety-privacy.md)。

## 相关文档

- [Dashboard 操作手册](08-dashboard.md) — 概览页与面板总体布局
- [CLI 操作手册](../reference/04-cli.md) — 框架自身 /fenix-* 技能详解
- [安全与隐私](17-safety-privacy.md) — 凭据与数据落盘的框架级纪律
- [帮助中心首页](../README.md) — 返回本帮助中心
