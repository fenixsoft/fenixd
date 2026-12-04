# Windows 工位（playgroup）使用指南

> 最后更新：2026-12-04 ｜ 适用版本：≥ v0.2.30

playgroup 是一个**可选独立安装**的 Windows 测试工位项目（独立仓库
fenixd-playgroup）：它把容器化工位与物理机端点统一成一个 CLI 操作面
（`python3 -m playgroup ...`），供 agent 执行远程命令、驱动桌面状态。
Fenix 框架对它是**只读消费、零硬依赖**：没装 playgroup 的机器上，框架核心
功能完全不受影响——Dashboard 不显示工位面板，agent 技能自动回退基线车道。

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

纪律约定（skill 与 agent 均遵守）：

- **drive 默认无截图**（`--text-only` 语义内建缺省）：产出无障碍树文本，不采
  视觉帧；确需视觉输出才显式加 `--allow-visual`（会被日志记录）。
- **`--dump-dir` 留痕**：诊断类调用显式加 `--dump-dir <目录>`，按调用落盘
  原始 MCP 请求/响应与无障碍树原文，便于事后核查。
- **只读优先**：观察类操作（describe / get_desktop_state / 只读文本命令）
  优先于变更类操作。
- 每次操作自动留痕于 `~/.fenix-playgroup/logs/<端点>.jsonl`，Dashboard
  面板的时间线即读它——用户在 GUI 中能实际看到 agent 对工位做了什么。

## 在 Dashboard 观察工位

安装了 playgroup 的机器上，Dashboard 概览页（统计卡行之下、项目清单之上）
会出现「Windows 工位（playgroup）」条件面板（面板语义详见
[Dashboard 操作手册](08-dashboard.md)）：

- **工位状态卡**：每个端点一张卡——端点名、形态（容器/物理机）、健康状态
  （健康/不可达）与驱动在线状态；不可达端点以降级样式并列呈现，不影响其他端点。
- **实况画面**：健康且带 viewer 的端点（容器工位）内嵌 noVNC 实况 iframe，
  经 Dashboard 同源反向代理加载（`/api/playgroup/viewer/<端点>/`）——代理只
  转发 registry 登记的 viewer 地址，其他地址一律拒绝。
- **操作时间线**：各端点最近的 JSONL 操作记录（默认尾部 50 条、倒序展示前
  10 条），每条含时间、动作、参数摘要、结果与耗时；日志文件中被并发写入
  截断的坏行会跳过并提示计数，不影响渲染。

未安装 playgroup 的机器上面板完全不出现；工位侧任何故障（探测超时、viewer
未运行等）也不会影响页面其余区块。

## 安装与注册

fenixd-playgroup 是独立项目，安装步骤见其自身文档；完成安装后，回到本框架
一侧只需注册 agent 技能软链：

```bash
# 方式一（推荐）：重跑框架 install.sh——skills/ 下全部技能统一软链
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
