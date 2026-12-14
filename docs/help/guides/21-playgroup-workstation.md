# Windows 工位（playgroup）使用指南

> 最后更新：2026-12-14 ｜ 适用版本：≥ v0.2.30

playgroup 是一个**可选独立安装**的 Windows 测试工位项目（独立仓库
fenixd-playgroup）：它把容器化工位与物理机端点统一成一个 CLI 操作面
（`python3 -m playgroup ...`），供 agent 执行远程命令、驱动桌面状态。
Fenix 框架对它是**只读消费、零硬依赖**：没装 playgroup 的机器上，框架核心
功能完全不受影响：Dashboard 不显示工位面板，agent 技能自动回退基线车道。

```mermaid
flowchart LR
    A[agent / Dashboard] --> B{探测双面}
    B -- registry 缺失<br/>或 describe 失败 --> F[未安装语义]
    F --> G[面板整块隐藏<br/>agent 回退 win-vm 基线车道]
    B -- 两面同时命中 --> C[统一 CLI 消费<br/>exec / drive / describe]
    C --> H[JSONL 操作留痕<br/>面板时间线可见]
```

## 我有工位吗（探测语义）

框架用**双面探测**判定 playgroup 可用，两面同时命中才视为已安装：

1. **manifest 面**：`~/.fenix-playgroup/registry.json` 存在且可解析；
2. **活性面**：`python3 -m playgroup describe --json` 在 5 秒窗口内返回
   `"installed": true`（在 fenixd-playgroup 仓目录下执行）。

任一面未命中（文件缺失、文件损坏、子进程超时、`installed: false`）一律按
「未安装」处理：Dashboard 的工位面板**整块隐藏**（不报错、不留空壳）、
agent 技能**回退基线车道**。探测结果缓存 60 秒，不会每次刷新都拉起子进程。

## 用 agent 消费工位（fenix-playgroup skill）

安装框架后，agent 侧有 `fenix-playgroup` 技能（`skills/fenix-playgroup/`，
随 install.sh 软链分发）。它是**探测式可选技能**：命中工位则经统一 CLI 操作，
未命中则静默回退 win-vm 基线车道继续任务，不报错终止。

统一 CLI 接口（均在 fenixd-playgroup 仓目录下执行）：

| 命令 | 用途 | 示例 |
|------|------|------|
| `describe --json` | 探测：manifest + 端点健康活性 | `python3 -m playgroup describe --json` |
| `exec <端点> -- <命令>` | SSH/PowerShell 文本通道（无截图） | `python3 -m playgroup exec win11 -- hostname` |
| `drive <端点> -- <工具> [k=v ...]` | MCP over SSH 结构化通道（桌面状态、点击等） | `python3 -m playgroup drive win11 -- get_desktop_state` |
| `push <端点> --local <宿主文件> --remote <路径>` | 文件投递（SFTP + sha256 校验） | `python3 -m playgroup push win11 --local ./repo.tar --remote C:/iv/repo.tar` |
| `kit install <端点> [--visible]` | 工位 Python 运行时幂等离线安装（Python embeddable + pytest 等）；`--visible` 让安装过程进桌面可见窗口 | `python3 -m playgroup kit install win11 --visible`（之后用 `C:/playgroup/py/python.exe`） |
| `run-visible <端点> --script <宿主 .ps1> [--keep]` | 工位桌面可见窗口执行脚本，同步返回输出与退出码；`--keep` 让窗口留到工位销毁（一次性工位） | `python3 -m playgroup run-visible win11 --script ./step.ps1 --keep` |

`push` / `kit` / `run-visible` 需要较新版本的 fenixd-playgroup；旧版本上这些命令
不存在时，agent 的脚本改经 `exec` 同步执行（输出重定向到工位文件后读回），投递
与运行时退回最小替代路径，并在判词 note 中留痕。`run-visible` 存在的原因：
`exec` 经 Windows OpenSSH（服务）执行，其中起的进程在 Session 0，Dashboard 里
内嵌的 VNC 桌面（交互会话）上不可见，且 SSH 会话结束即被杀。

纪律约定（skill 与 agent 均遵守）：

- **drive 默认无截图**（`--text-only` 语义内建缺省）：产出无障碍树文本，不采
  视觉帧；确需视觉输出才显式加 `--allow-visual`（会被日志记录）。
- **`--dump-dir` 留痕**：诊断类调用显式加 `--dump-dir <目录>`，按调用落盘
  原始 MCP 请求/响应与无障碍树原文，便于事后核查。
- **只读优先**：观察类操作（describe / get_desktop_state / 只读文本命令）
  优先于变更类操作。
- 每次操作自动留痕于 `~/.fenix-playgroup/logs/<端点>.jsonl`，Dashboard
  面板的时间线即读它，用户在 GUI 中能实际看到 agent 对工位做了什么。

## 多形态工位（windows / windows-ssh / linux-ssh / android）

fenixd-playgroup 可提供四种工位形态，`describe --json` 的端点条目带 `flavor`
字段（缺字段按 `windows`），顶层 `capabilities` 上报
`windows_ssh` / `linux_ssh` / `android` / `terminal` 能力键。**先按 `flavor`
选命令面，不支持的命令不要盲试**：

| flavor | 命令面 | 边界与替代路径 |
| --- | --- | --- |
| `windows` | `exec`（PowerShell）/ `drive` / `push` / `kit` / `run-visible` | 无 |
| `windows-ssh` | `exec`（PowerShell）/ `push` | 无桌面：`drive` / `run-visible` 不可用；桌面类场景改用 `exec` 完成可命令化部分，不可执行的如实判词 |
| `linux-ssh` | `exec`（bash，工作目录 `/workspace`，自带 python3）/ `push` / `kit`（快速路径） | 无桌面：`drive` / `run-visible` 不可用 |
| `android` | `exec`（经 adb shell）/ `playgroup adb <端点> -- <子命令>` / `push` | 无 `drive` / `run-visible` / `kit`：装 APK、`input`、`uiautomator` 等一律经 `playgroup adb` 透传 |

集成验证轮按形态建容器：`windows` 分配 SSH / viewer / RDP 三端口（旧版
playgroup 调用序列零变化）；`windows-ssh` / `linux-ssh` 仅分配 SSH 端口；
`android` 分配 adb 与 viewer 端口。形态可用性由 `capabilities` 门控——未上报
新能力键的旧版 playgroup 等价于仅 `windows` 可用，行为与升级前一致。

轮次形态来源优先级：触发请求显式 `flavor`（详情页 / 轮次弹窗选择器）>
配置 `iv.flavor` > `windows`。配置键示例（项目级 `.fenix/config.yaml`）：

```yaml
iv:
  flavor: linux-ssh   # windows（缺省）/ windows-ssh / linux-ssh / android
```

自动追加轮只取配置值；配置了未就绪形态时轮次以 infra 失败落账（原因=工位形态
未就绪，不建容器、不重试）。手动触发非法形态返回 400；形态合法但未就绪时前端
提示「该工位形态未就绪」且不发起轮次。

## 在 Dashboard 观察工位

概览页的「Windows 工位（playgroup）」常驻面板（状态卡 / 实况 iframe / 操作
时间线）已随 add-integration-verify **整体移除**：工位观察的消费场景是
「观察某个 SPEC 的集成验证过程」，按需观察收敛到 SPEC 详情页——运行时间轴
的集成验证节点与轮次弹窗（节点形态、三类实况弹出窗口——桌面 / Android 画面 /
只读终端、场景清单与 JSONL 日志尾读详见
[Dashboard 操作手册](08-dashboard.md)）。viewer 同源反代
（`/api/playgroup/viewer/<端点>/`，只转发 registry 登记地址）与
`/api/playgroup/summary`（端点白名单新增 `flavor` / `viewer_kind` /
`terminal_available`）、`/api/playgroup/logs/<端点>` 只读接口原样保留。

未安装 playgroup 的机器上集成验证入口给出未安装提示（不发起轮次、无 5xx）；
工位侧任何故障也不会影响页面其余区块。

## 集成验证的容器消费语义

集成验证轮（add-integration-verify）是 fenixd 对工位的**生命周期型消费**，
与上文 agent 会话的一次性 exec/drive 消费不同：

- **每轮独占容器**：每个集成验证轮独占一个容器工位（期望端点名
  `iv-<spec>-<轮次>` 形态；CLI 暂不支持自定义 id 时以轮次台账的
  「轮↔实际端点」映射为准），多 SPEC 的集成验证轮并行进行、容器互不共享。
- **冷机首度 create 解包窗口**：镜像 `VOLUME /storage` 使每轮容器获得全新匿名卷
  （内容复制秒级完成），真正的慢在冷机首次 create 的 ~30GB 镜像层解包——
  可达 30 分钟、无进度事件（README「镜像跨机部署」第 3 条），解包完成后
  create 秒级；请勿在解包中途销毁容器，否则缓存不完整、每轮都冷启动
  （孤儿匿名卷可用 `docker volume prune` 回收）。
- **用后即毁**：轮次进入终态（通过/失败/已终止）后系统对该轮容器执行
  `playgroup destroy` 并确认 registry 端点移除；daemon 崩溃重启后的巡检
  会把 registry 中 `iv-` 前缀且无活跃轮对应的孤儿端点标记销毁。
- **并行上限**：同时执行的轮数受 `iv.max_parallel` 配置上限约束（缺省 2），
  超出的轮次排队等待，防多容器内存叠加失控。
- **缺席降级**：playgroup 未安装的机器上发起轮次立即以 infra 失败落账
  （原因=工位未安装），不创建容器、不重试、不告警，fenix 核心与其余车道
  零感知（测试套件在无 playgroup 机器上全绿）。

## 安装与注册

fenixd-playgroup 是独立项目，安装步骤见其自身文档；完成安装后，回到本框架
一侧只需注册 agent 技能软链：

```bash
# 方式一（推荐）：重跑框架 install.sh，skills/ 下全部技能统一软链
./install.sh

# 方式二：人工注册单条软链
ln -sfn /root/fenixd/skills/fenix-playgroup ~/.claude/skills/fenix-playgroup
readlink ~/.claude/skills/fenix-playgroup   # 校验指向正确
```

注册后新开的 agent 会话即可加载 fenix-playgroup 技能。若软链已存在但指向
异常，用上面的 `ln -sfn` 原子重指即可（幂等）。

让 Dashboard 面板生效：重启 dashboard 进程（新路由与前端产物随重启加载）。

## 远程访问实况（frp 部署注记）

viewer 端口绑定在 `127.0.0.1`（8006/8007/8009 系），本机浏览器直连可达；
远程用户经 frp 隧道访问 Dashboard（8787）时，实况画面走**同源反向代理**，
不需要为 viewer 端口单独开隧道。仅当反向代理的 WebSocket 透传在特定部署
形态下受阻时（面板实况黑屏、浏览器控制台报 WebSocket 连接失败），回退方案
是为 viewer 端口加一条 frp 透传（如 8007 → 本机 8007），此时实况直连 viewer
端口、其余面板功能不受影响。

## 凭据与安全纪律

- 工位凭据（SSH 密码等）只存在于 fenixd-playgroup 仓的 gitignored `.env`
  （权限 0600），由其 CLI 自行读取；框架侧不存储、不透传任何凭据。
- Dashboard 的工位 API 是**只读白名单载荷**：端点的 SSH 地址、用户名与凭据
  引用不会出现在任何 API 响应中。
- 数据落盘敏感面的一般纪律见[安全与隐私](17-safety-privacy.md)。

## 相关文档

- [Dashboard 操作手册](08-dashboard.md) — 概览页与面板总体布局
- [CLI 操作手册](../reference/04-cli.md) — 框架自身 /fenix-* 技能详解
- [安全与隐私](17-safety-privacy.md) — 凭据与数据落盘的框架级纪律
- [帮助中心首页](../README.md) — 返回本帮助中心
