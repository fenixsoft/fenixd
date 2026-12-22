# Fenix Harness 全新环境部署手册（Linux / Windows × Claude Code / dsh web）

> 最后更新：2026-12-03 ｜ 适用版本：≥ v0.2.30

> 目标读者：负责部署的 agent / 运维。目标：在**完全干净**的 Linux 或 Windows 机器上，
> 从零装好 Fenix Harness 框架（含全部依赖），并按需装配 agent 执行 harness：
> **Claude Code**（CLI 通道，缺省）与 **dsh web**（DeepSeek Harness web GUI + 插件全家桶）二选一或双装。
>
> 本手册每阶段末尾带**验证门**；上一阶段验证不过不要进入下一阶段。
> 维护约定：版本基线随「版本兼容表」走（dsh 用最新稳定版，其余见表），升级任一组件前先读它。

## 0. 组件总览与支持矩阵

> **部署范围声明（先读，AI 代部署必读）**：本手册分两类内容，规则不同：
>
> **① 基线（§1 §3 §4 §8 §9，全部必做）**：框架获取与安装、daemon 服务化、验收。
> AI/agent 代部署**不得询问"部署深度/档位"**、不得把 §8 daemon 服务化降格为可选项。
>
> **② harness 面（§5/§7 本册 + [dsh 环境装配手册](https://raw.githubusercontent.com/fenixsoft/dsh-plugins/refs/heads/main/docs/install-dsh-plugins.md)（下称「dsh 手册」，原 §2/§6 已整体迁入），按用户现有环境择一）**：**用户在哪个 harness 环境里，
> 就装进哪个环境**，不要两套都装。判定顺序：机器上已有 Claude Code（`claude` CLI +
> `~/.claude`）→ 走 §5；已有 dsh（`~/.dsh` / 桌面版 / `dsh web`）→ 走 dsh 手册 + 本册 §7；两者
> 都有或都不明确 → **问用户一次"你日常用哪个 harness"**（这是唯一合法的环境确认问题，
> 不是档位问题；同一次询问顺带确认 §3 目录）。**不要为冒烟主动索要 LLM key**。多数
> 形态免 key（claude 通道用 harness 认证；dsh 通道无链分配回落 profile 默认档，见 §9.0
> 的三态表述）；仅冒烟失败且日志出现 `MISSING_CREDENTIAL` 时才按 §9.0/§10 补配
> （§10 排障，不是安装步骤）。
>
> 之后切换 harness = 补装另一面的对应章节即可（框架不用重装），见 §5.3。

**支持矩阵**（两 OS × 两 harness 全组合支持；行 = 用户现有 harness 环境）：

| 用户现有环境 | Linux | Windows |
| --- | --- | --- |
| **Claude Code** | §1 → §3 → §4a → §5 → §8 → §9 | §1 → §3 → §4b → §5 → §8 → §9 |
| **dsh（桌面版 / web）** | §1 → dsh 手册 §1–§8 → §3 → §4a → §7 → §8 → §9 | §1 → dsh 手册 §1–§8 → §3 → §4b → §7 → §8 → §9 |

注 1：claude CLI 同时是 §4 安装器硬门（缺则安装器不装 skills/PATH）；dsh 环境用户
也需先有 claude CLI（§1），但**不需要**做 §5 的 claude harness 面。
注 2：`agent.harness` 选 `claude` 还是 `dsh`（§5.3）只改变**运行期谁派发子代理**；
两条 harness 路径可共存于同一机器，切换见 §5.3。

> **生效目标（设计承诺）**：安装作用于你**现有的** dsh（桌面版 / `dsh web`）与 Claude Code
> 环境：dsh 插件与配置注册进**现有实例实际加载的 profile**（dsh 手册 §2 先确定 profile，注册完
> 重启现有实例即生效；桌面版与 CLI 共享 `~/.dsh`），Claude Code 技能装进全局
> `~/.claude/skills`（现有 REPL 直接出现 `/fenix-*`）。**全程不新建并行 GUI 环境。**

**组件清单**：

| 组件 | 作用 | 来源 | 适用面 |
| --- | --- | --- | --- |
| Fenix Harness 框架 | Fenix 研发闭环本体（CLI/daemon/dashboard/skills） | Release 制品（§3A）/ `github.com:fenixsoft/fenix-harness.git` | **必装**（基线） |
| Claude Code CLI | agent 执行通道 A（每子代理一个 claude 子进程）；同时是 §4 安装器硬门 | npm `@anthropic-ai/claude-code` | **必装**（基线：安装硬门；claude 环境另作运行通道） |
| dsh（DeepSeek Harness） | agent 执行通道 B 运行时 + web GUI（`dsh web`） | npm `@deepseek-ai/dsh` | **dsh 环境**（dsh 手册 §1；已有桌面版的用户 CLI 与其共享 `~/.dsh`） |
| dsh-bundle | Fenix Harness → dsh 的 headless 派发通道（无人值守执行） | Fenix Harness 制品内 `dsh-bundle/`（dist 预构建） | **dsh 环境**（§7） |
| dsh-plugins | dsh web 的 fenix 插件全家桶（skill 桥接/dashboard 面板/品牌/搜索等） | Release 制品（dsh 手册 §3）/ `github.com:fenixsoft/dsh-plugins.git` | **dsh 环境**（dsh 手册 §2–§8） |
| NSSM（仅 Windows） | Fenix Harness daemon 服务承载 | 2.24 线，推荐 2.24-101+ | **必装**（§4b/§8） |
| systemd user unit（仅 Linux） | Fenix Harness daemon 服务承载 | Fenix Harness 内建（`core/systemd_hosting.py`） | **必装**（§8） |

**版本兼容表（基线；dsh 用最新稳定版）**

| 组件 | 版本 | 说明 |
| --- | --- | --- |
| dsh CLI | **最新稳定版**（npm latest，不钉版） | Fenix Harness 侧版本门为**下限制**（`dsh_adapter` 的 `DSH_MIN_VERSION` 与 dsh-bundle peer `>=` 同一下限，随 Fenix Harness 发布线同步维护）：**下限及以上（含更高 rc 与正式版）一律接手**，仅低于下限才拦截，处置见 dsh 手册 §4（`allow-version --accept-risk`），并重跑 §9 验收。Claude Code 通道无此约束 |
| `@deepseek-ai/cordis` | 随 dsh 宿主运行时解析 | bundle/插件 peer；bundle 目录内独立 `npm install` 仅调试用（§7） |
| Claude Code CLI | 跟随官方最新稳定版 | 无钉扎；Fenix Harness 以原生 CLI 子进程方式调用（claude_adapter），只要求 `claude --version` 可执行 |
| Node.js | ≥ 24 | dsh（`node:sqlite`）、插件构建、dashboard 构建统一基线 |
| pnpm | ≥ 10 | 插件构建与 profile workspace |
| Python | ≥ 3.10 | Fenix Harness 框架 |

## 1. 通用前置（两平台、两 harness 都做）

1. **Node.js ≥ 24** 与 **pnpm ≥ 10**：
   ```bash
   # Linux（nvm）或 Windows（官网安装包）装 Node 24 LTS 后：
   export COREPACK_ENABLE_DOWNLOAD_PROMPT=0   # Windows 用 set；非交互/自动化环境必设（否则 corepack 首次拉取会挂起等输入）
   corepack enable && corepack prepare pnpm@latest --activate
   node --version && pnpm --version        # 期望 v24.x / 10.x
   # corepack 因权限/沙箱失败（EPERM 写 Program Files 等）时的等价替代：
   #   npm install -g pnpm   （自动用 §1 的 registry 镜像）
   # 验证一律以 pnpm --version 输出为准，不依赖安装路径。
   ```
   国内网络建议先切 npm 镜像（registry.npmjs.org 直连可能长时间无输出）：
   `npm config set registry https://registry.npmmirror.com && pnpm config set registry https://registry.npmmirror.com`。
   **pip 同理**：症状为「index 页可达但包文件 403/超时」（第三方镜像劣化），逐命令覆盖：
   `py -3 -m pip install <pkg> -i https://mirrors.aliyun.com/pypi/simple/`（或
   `-i https://pypi.org/simple`）；自动化环境也可 `setx FENIX_PIP_INDEX_URL <镜像地址>`
   让 install.ps1 自动透传 `--index-url`。
2. **git**（干净机器安装：Windows `winget install Git.Git`；Debian/Ubuntu `apt-get install -y git`；RHEL/Fedora `dnf install -y git`）。
3. **Python 3.10+**（Windows 用 python.org 安装包，勾选「Add to PATH」与 py launcher）。
4. **Claude Code CLI**：`npm install -g @anthropic-ai/claude-code && claude --version`。
   双重身份：①它本身就是 **Claude Code harness 的运行时**（§5）；
   ②Fenix Harness 两个安装器（§4）都把 `claude --version` 作**硬门**（缺失直接 exit 1、不装 skills/PATH）；
   即使本机最终只用 dsh 通道也必须装。
5. **LLM API Key**：一个 OpenAI 兼容（或 Anthropic 兼容）端点 + key，**提供商任选**
   （bigmodel.cn / DeepSeek / OpenAI / 自建网关均可，手册示例一律提供商无关）。
   **key 的存放优先级**（环境变量不是 key 的家）：
   ① GUI 凭据库：dsh Models 页登录/「从 Claude Code 导入」（dsh 手册 §6），存
   `~/.dsh/.credentials.yaml`；
   ② 项目配置文件：Fenix Harness `.fenix/config.yaml` 的 `llm.providers[i].apikey`
   字段（gitignored，§7）；
   ③ 环境变量**仅作兜底**（手工调试 headless / 无人值守注入），命名一律用中性的
   **`LLM_API_KEY`**（不绑定任何提供商名）。Claude Code 的
   `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN` 属 Claude Code 协议自有名，不受此约束。

## 2. 阶段 A：安装 dsh 运行时（仅 dsh harness 环境需要，见 §0 harness 面规则）

> **本节已迁移**：dsh 运行时安装与 dsh 插件装配整册由 dsh-plugins 仓库维护，见
> **[dsh 环境装配手册 §1](https://raw.githubusercontent.com/fenixsoft/dsh-plugins/refs/heads/main/docs/install-dsh-plugins.md)**
> （网页版：[github.com/fenixsoft/dsh-plugins](https://github.com/fenixsoft/dsh-plugins/blob/main/docs/install-dsh-plugins.md)）。
> 迁移原因：插件清单与装配循环由插件仓 `gen_plugin_docs.py` + `plugin-doc-sync`
> workflow 自动同步，消除跨仓文档漂移。
## 3. 阶段 B：获取 Fenix Harness 制品（推荐）或源码（开发者）

**两条路径二选一**：默认走 **制品路径**（GitHub Release 预构建包，含 dashboard dist、
dsh-bundle dist、双平台安装脚本，免 Node 工具链）；克隆源码仅供开发者改代码用。

### 3A. 制品路径（默认推荐）

> **解压目标目录：动手前必须向用户确认准确路径**（AI 代部署时以提问卡或直接提问落实，
> 不得自作主张默认）。建议默认值：Linux/macOS `~/fenix-harness`、Windows `%USERPROFILE%\fenix-harness`
> （用户目录下，**不要**落在盘根如 `C:\fenix-harness` 或系统目录）；用户指定后按指定值执行。
> 路径硬性要求见 §4b（仅限 ASCII、无中文/空格）。

Linux/macOS：

```bash
V=$(curl -s https://api.github.com/repos/fenixsoft/fenix-harness/releases/latest | grep -m1 '"tag_name"' | cut -d'"' -f4)
# 镜像优先、官方回退（镜像只加速传输；--fail + 超时保证断流/5xx 时自动落到官方直连。
# 与 §12 自动更新引擎同口径：缺省镜像 ghfast.top；gh-proxy.com 已于 2026-10-13 停服勿用）：
curl -L --fail --connect-timeout 20 --max-time 600 -o "fenix-harness-${V}.tar.gz" \
  "https://ghfast.top/https://github.com/fenixsoft/fenix-harness/releases/download/${V}/fenix-harness-${V}.tar.gz" \
  || curl -L --fail --connect-timeout 20 --max-time 600 -o "fenix-harness-${V}.tar.gz" \
  "https://github.com/fenixsoft/fenix-harness/releases/download/${V}/fenix-harness-${V}.tar.gz"
sha256sum -c <(curl -sL "https://github.com/fenixsoft/fenix-harness/releases/download/${V}/fenix-harness-${V}.sha256")   # 两个文件都应 OK（.sha256 一律官方直连取，校验信任锚不过镜像）
mkdir -p <用户确认的目录> && tar -xzf "fenix-harness-${V}.tar.gz" -C <用户确认的目录>
# 下文以 <repo> 指代框架根目录（= <用户确认的目录>/fenix-harness-<版本号>）
```

Windows（PowerShell）：

```powershell
$V = (Invoke-RestMethod "https://api.github.com/repos/fenixsoft/fenix-harness/releases/latest").tag_name
# 镜像优先、官方回退（v0.1.5 实测：国内官方直连收尾阶段 ~10KB/s 濒断流；镜像只加速传输，
# 两条路最终都必须做下方 sha256 强校验：.sha256 一律用官方直连地址下载比对，信任锚不过镜像）。
# 缺省镜像 ghfast.top（与 §12 自动更新引擎同口径；gh-proxy.com 已于 2026-10-13 停服勿用）。
# 下载 + sha256 强校验（v0.1.9 实测勘误 C3/C4：①Invoke-WebRequest 直连会挂死且
# -TimeoutSec 不中断传输（实测 10 分钟挂起）；②官方 .sha256 经 IWR 跨域重定向
# （release-assets.githubusercontent.com）读取常被截断，改用 curl.exe 全程 + 尺寸预检）：
curl.exe -L --fail --connect-timeout 20 --max-time 600 -o "fenix-harness-$V.zip" `
  "https://ghfast.top/https://github.com/fenixsoft/fenix-harness/releases/download/$V/fenix-harness-$V.zip"
if ($LASTEXITCODE -ne 0) {   # 镜像失败（断流/超时/5xx）→ 回退官方直连
  curl.exe -L --fail --connect-timeout 20 --max-time 600 -o "fenix-harness-$V.zip" `
    "https://github.com/fenixsoft/fenix-harness/releases/download/$V/fenix-harness-$V.zip"
}
# 尺寸预检（先比 API size 再算哈希，截断残片凭尺寸即可识别，实测出过 9.2MB/13.9MB 残片）：
$api = curl.exe -s "https://api.github.com/repos/fenixsoft/fenix-harness/releases/latest" | ConvertFrom-Json
$size = ($api.assets | Where-Object name -eq "fenix-harness-$V.zip").size
if ((Get-Item "fenix-harness-$V.zip").Length -ne $size) { throw "下载不完整：expect=$size actual=$((Get-Item "fenix-harness-$V.zip").Length)" }
# sha256 校验（.sha256 文件同样经 curl.exe -L 读取；GitHub API assets[].digest 作交叉印证）
$expect = (curl.exe -sL "https://github.com/fenixsoft/fenix-harness/releases/download/$V/fenix-harness-$V.sha256") -split "`n" |
    Where-Object { $_ -match 'fenix-harness-.+\.zip' } | ForEach-Object { ($_ -split '\s+')[0] }
$actual = (Get-FileHash "fenix-harness-$V.zip" -Algorithm SHA256).Hash.ToLower()
if ($expect -ne $actual) { throw "sha256 mismatch: expect=$expect actual=$actual" }
Expand-Archive "fenix-harness-$V.zip" -DestinationPath <用户确认的目录>
# <repo> = <用户确认的目录>\fenix-harness-<tag 原样>（**含 v 前缀**，如 fenix-harness-v0.1.5，解压目录名与
# Release tag 完全一致；自动化脚本不要手拼 "fenix-harness-0.1.5"，建议
# (Get-ChildItem <用户确认的目录> -Directory -Filter 'fenix-harness-*').FullName 动态发现）
```

> 制品内容（`VERSION` 文件记录版本）：全量 `bin/`（含 daemon supervisor 与验收器）、
> skills、`fenix-init`、`install.sh` + `install.ps1`、docs、**预构建**的
> `core/dashboard/static/dist` 与 `dsh-bundle/dist`、`schemas/`（fenix_spec.py 运行期
> 硬读，v0.1.1 制品曾缺致 `status` 必崩）、`vendor/`（dashboard 架构页硬读）。
> §4 的 dashboard 构建步与 §7 的 bundle 构建步对制品安装**全部免做**（改跑各自的 dist 存在性验证）。
>
> **git 归档（codeload tarball）与 Release 制品的目录差异**：codeload 还含 tests/、
> .github/、spec 历史等开发面（5000+ 文件）；运行期必需差异历史上只有 `schemas/` 与
> `vendor/` 两处（**v0.1.2 起制品已含**，v0.1.0/v0.1.1 制品缺，缺件时从
> `https://codeload.github.com/fenixsoft/fenix-harness/tar.gz/refs/tags/<V>` 解压对应目录补齐）。
> Release zip 下载默认镜像优先、官方回退（已内置于上方两段命令；镜像只加速传输，
> `.sha256` 仍官方直连取）。镜像与官方直连都失败时：换备用镜像
> `https://ghproxy.net/https://github.com`（大文件实测 ~30KB/s，仅备用）或 codeload
> tarball 备选，大资产可脚本化 Range 断点续传；无论哪条路，**sha256 校验不得省略**。

### 3B. 源码路径（开发者）

```bash
# <用户确认的目录> 下执行：
git clone https://github.com/fenixsoft/fenix-harness.git      # HTTPS 为主（免配 SSH key；私有仓库走 credential store）
# 备选：SSH 形态 git@github.com:fenixsoft/fenix-harness.git（需预置 SSH key）
# 下文以 <repo> 指代 Fenix Harness 仓库根目录（= 上面确认的目录里的 Fenix Harness）
```

> 区别：git clone **不含** `core/dashboard/static/dist`（不入 git），源码形态必须执行
> §4 的 dashboard 构建步与 §7 的 dsh-bundle 构建步。
>
> **Windows 读者注意**：dsh 手册与 §7 起的循环命令是 bash 语法，建议在 **Git Bash**（§1 安装的 git 自带）
> 中执行后续章节；PowerShell 用户亦可逐条手动执行。

## 4. 阶段 C：安装 Fenix Harness 框架（平台分叉）

### 4a. Linux

```bash
cd <repo>
bash install.sh
```

安装器（幂等，可重跑）自动完成：

- 依赖检查：python3 ≥ 3.10 / git / claude CLI（硬门）；
- pip 依赖：PyYAML ≥ 6.0、httpx ≥ 0.24 必装，jsonschema ≥ 4.17 可选（api 场景 json_schema 断言用）；
- skills 软链：`<repo>/skills/*` → `~/.claude/skills/`
  （8 个 fenix-* 技能：approve/archive/dashboard/new/process/prototype/setup/status；
  Claude Code 原生扫描该目录，dsh web 经 `fenix-skill-provider` 插件扫描，见 §5.4/dsh 手册 §8）；
- `fenix-init` 命令：软链到 `~/.local/bin`（不在 PATH 时按提示写 shellrc）；
- 用户级默认配置：从 `.fenix/config.user.template.yaml` 生成 `~/.fenix/config.yaml`
  （权限 0600；幂等，已存在则跳过不覆盖，存量文件含 apikey 等用户数据）。
  模板只含注释文档、不固化默认值，未写出的键由框架代码默认值兜底、升级自动跟随；
  全新安装后 Dashboard 设置页「用户级」模式不再提示「配置文件不存在」。
  > 服务化形态注记：Linux 服务承载为 systemd **user** unit（以安装用户身份运行，
  > `~` 天然正确），上述自举承诺在 daemon 服务化下同样成立；Windows NSSM 服务化
  > （LocalSystem）的 `USERPROFILE` 漂移由 §8 服务环境注入保障
  > （`pal.install_unit` 已默认注入，见 §8「Windows 服务化部署」）。

**dashboard 构建**（仅 §3B 源码路径需要；§3A 制品已内置 dist，跳过本步）：

```bash
cd <repo>/core/dashboard/static
npm install --no-audit --no-fund
npm run build            # 产出 dist/index.html（umi/max 构建）
```

**验证门 C-Linux**：

```bash
python3 -c "import yaml, httpx, psutil; print('deps ok')"
fenix-init --help 2>&1 | head -3        # 命令可达
ls ~/.claude/skills/ | grep fenix- | wc -l   # = 8
ls ~/.fenix/config.yaml                      # 用户级默认配置已生成
ls <repo>/core/dashboard/static/dist/index.html
# 制品完整性前哨（v0.1.1 制品曾缺 schemas/ 致 fenix_spec.py status 必崩）
ls <repo>/schemas/spec-driven/schema.yaml    # True；缺失 = 制品打包缺陷，按 §3A 注记补齐再继续
ls <repo>/vendor/floorplan/SKILL.md          # True（dashboard 架构页硬读）
```

### 4b. Windows

> **管理员身份**：本节系统准备（长路径注册表、开发者模式、NSSM 落 `C:	ools` + 机器 PATH）
> 与 §8 服务注册（`nssm install` / `pal.install_unit`）需要管理员 PowerShell。
> **dsh 桌面版也建议以管理员启动**（右键 → 以管理员身份运行，或快捷方式属性勾选）：
> 其派生的 agent 会话继承提升令牌，可直接执行服务操作。自检：
> `whoami /groups` 含 `S-1-16-12288`（High Mandatory Level）即为提权态。
> 权限边界：install.ps1 本体、skills 链接（junction 免提权）、fenix-init shim + 用户 PATH
> 均不需要管理员，仅系统准备与服务注册需要。
>
> **控制台与数据链路编码**（显示面 + 数据面都管）：
> ① 显示：GBK 代码页控制台会把中文/✓ 显示为 `?`，执行前 `chcp 65001`；install.ps1 的
> 结果行是 ASCII 标记（`[OK]/[SKIP]/[WARN]/[FAIL]`），按标记判读；
> ② 落盘解析：PS 5.1 的 `>` 重定向默认 **UTF-16LE**，JSON/UTF-8 产物**禁用裸 `>`**；
> 落 UTF-8 文件用 .NET API 显式无 BOM 写入（v0.1.9 实测勘误 A3：`| Out-File
> -Encoding utf8` 在 PS 5.1 仍落 **UTF-8 BOM**（EF BB BF），dsh `readProfileManifest`
> 等严格解析器读到文件头 `239,187,191` 直接炸）：
> ```powershell
> [System.IO.File]::WriteAllText($path, $text, [System.Text.UTF8Encoding]::new($false))
> ```
> ③ Python 子进程读流：先 `$env:PYTHONIOENCODING='utf-8'`（或 `PYTHONUTF8=1`），
> 防 GBK 控制台下子进程输出捕获 `UnicodeDecodeError: gbk`；
> ④ 读 UTF-8 文件显式 `Get-Content -Encoding UTF8`。
>
> **PATH 时效性**：机器/用户 PATH 变更**只对新进程生效**，同一 shell 里继续执行需要
> 新 PATH 的命令（如 `pal.install_unit` 探测 nssm），先把目录并入当前进程 PATH
> （`$env:PATH += ';C:\tools\nssm'`）或直接用全路径。
>
> **脚本编码**：`install.ps1` 以 **UTF-8 with BOM** 入库（PS 5.1 中文区域按 ANSI 读无 BOM
> 脚本会 ParserError）。用 git clone / codeload tarball 原样获取即可；**复制粘贴内容重建
> 文件会丢 BOM**，此时先补 BOM 或改用 `pwsh -File`（PS7 不依赖 BOM）。

**系统级一次性准备（管理员 PowerShell）：**

> **路径硬性要求**：Fenix Harness 与 dsh-plugins 的克隆目标路径仅限 ASCII 字母数字、
> 无中文/空格（§3：准确路径必须向用户确认，建议放用户目录下），含中文/空格的路径会使 `fenix-init.cmd` shim
> 与 link: 解析异常（python 报 `[Errno 22] Invalid argument` 或 `can't open file 'C:\????\...'`）。

```powershell
# 长路径支持（Fenix Harness 骨架 junction/symlink 链上常见 >260 字符路径；未开启会间歇性 FATAL）
Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem' -Name LongPathsEnabled -Value 1
# 开发者模式（允许非管理员创建 symlink；不开则安装器降级 junction/copy）
# 首选：设置 → 更新和安全 → 开发者模式 → 打开；自动化可用：
reg add "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock" /v AllowAllTrustedApps /t REG_DWORD /d 1 /f
reg add "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock" /v AllowDevelopmentSignedApps /t REG_DWORD /d 1 /f
```

**NSSM（daemon 服务承载，Windows 专用）**：版本基线 **2.24 线，推荐 2.24-101+**
（Win10/Server 2016+ 官方推荐；纯 2.24 在 Win10+ 有官方已知的服务启动问题）。
下载逐级降级（nssm.cc 现状：HEAD 可达但 GET 间歇 503，失败即换下一源，勿反复重试）：
① `https://nssm.cc/ci/nssm-2.24-101-g897c7ad.zip`
② `http://files.evilt.win/nssm/nssm-2.24-101-g897c7ad.zip`（Jellyfin 构建镜像）
③ `winget install -e --id NSSM.NSSM`

```powershell
# 解压后校验 nssm.exe 可执行。注意 zip 根多一层版本目录（v0.1.5 实测：
# <解压目录>\nssm-2.24-101-g897c7ad\win64\nssm.exe），不要手拼路径，递归发现：
New-Item -ItemType Directory -Force C:\tools\nssm | Out-Null
$nssm = Get-ChildItem <解压目录> -Recurse -Filter nssm.exe |
        Where-Object { $_.Directory.Name -eq 'win64' } |
        Select-Object -First 1
Copy-Item $nssm.FullName C:\tools\nssm\
# 勿用 setx PATH /M（1024 字符截断风险），用 .NET API 追加机器 PATH（pal 只探 PATH 找 nssm）：
$mp = [Environment]::GetEnvironmentVariable('Path','Machine')
[Environment]::SetEnvironmentVariable('Path', ($mp.TrimEnd(';') + ';C:\tools\nssm'), 'Machine')
nssm version                                   # 期望 2.24 或 2.24-101+（新开会话生效）
```

**框架安装（普通 PowerShell，在仓库根）：**

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

> **自动化/CI（无控制台、stderr 被重定向）环境：pip 预装是正式前置步骤**（v0.1.5 实测
> 预装后安装器零 WARN/FAIL）：PS 5.1 会把 pip 的 `WARNING: The script xxx.exe is
> installed in ... not on PATH` 转成终止性 NativeCommandError 把安装器中途打断。
> 跑安装器**之前**先手工装齐：
> `py -3 -s -m pip install --no-warn-script-location psutil pywin32 PyYAML httpx jsonschema`
> （v0.1.9 实测勘误 A5：**`-s` 必须带上**，禁 user site-package，依赖落解释器级
> site-packages；否则 pip 预装进用户目录，与 §8 NSSM `LocalSystem` 服务的可见性预警相撞）。

安装器（幂等）自动完成：

- 依赖检查：python 3.10+（py launcher 优先）/ git / claude CLI（硬门）；
- pip 依赖（`requirements-win32.txt` 同源）：`psutil>=5.9`、`pywin32>=306` 必选，
  `PyYAML>=6.0`、`httpx>=0.24` 基线，`jsonschema>=4.17` 可选；
  探测用 `importlib.util.find_spec`（pip 包名 ≠ import 模块名：pywin32→win32api、PyYAML→yaml）；
- skills 链接：symlink → junction → copy 三级降级（copy 形态升级需重跑安装器刷新）；
- `fenix-init.cmd` shim 写入 `%LOCALAPPDATA%\FenixHarness\bin` 并加入用户 PATH；
- 用户级默认配置：从 `.fenix\config.user.template.yaml` 生成 `%USERPROFILE%\.fenix\config.yaml`
  （幂等，已存在则跳过不覆盖；语义同 4a Linux 段说明）。

**dashboard 构建**（仅 §3B 源码路径需要；§3A 制品已内置 dist，跳过，同 4a：`cd <repo>\core\dashboard\static` 后 `npm install` + `npm run build`）。

**验证门 C-Windows**：

```powershell
# 制品完整性前哨（v0.1.0 制品曾缺 .fenix 模板致 fenix-init 必崩，先探再走）
Test-Path <repo>\.fenix\config.template.yaml                             # True；False = 制品打包缺陷，先补齐再继续
Test-Path <repo>\schemas\spec-driven\schema.yaml                        # True（fenix_spec.py 硬读；v0.1.1 曾缺）
Test-Path <repo>\schemas\spec-driven\templates\tasks.md                 # True
Test-Path <repo>\vendor\floorplan\SKILL.md                              # True（dashboard 架构页硬读）
py -3 -c "import psutil, win32api, yaml, httpx; print('deps ok')"
fenix-init --help 2>&1 | Select-Object -First 3        # ⚠ 必须带 --help：裸 fenix-init 会以当前目录为目标写骨架
(Get-ChildItem $env:USERPROFILE\.claude\skills -Filter "fenix-*").Count   # = 8
Test-Path $env:USERPROFILE\.fenix\config.yaml                             # True（用户级默认配置）
Test-Path <repo>\core\dashboard\static\dist\index.html                  # True（dashboard 构建产物，与 §4a 门对齐）
```

## 5. 阶段 D：agent harness 选型与 Claude Code 通道

### 5.1 harness 模型

Fenix Harness 的每个子代理（SPEC 实现、验证 Agent 等）跑在一种 harness 进程边界上，
由项目 `.fenix/config.yaml` 顶层 `agent.harness` 选择：

| 值 | 语义 | 依赖 |
| --- | --- | --- |
| `claude`（**缺省**） | 每个子代理一个 Claude Code CLI 子进程（原生 stream-json 事件流） | 仅 claude CLI（§1.4），**无任何 dsh 组件** |
| `dsh` | DSH headless 通道（经 fenix-dsh-bundle 派发） | dsh 手册 §1 + §7 bundle 全链 |

要点：配置**热载**，只影响下一次派发（在飞 run 按原通道跑到收口，排水语义不截断）；
`dsh` 通道派发前置健康检查校验 bundle 安装/版本/挂载，不通过该次派发 fail-fast 终态，
**绝不静默回退 claude**；非法值回退 `claude` 并 WARNING。
详细切换/回切运维见 `runbooks/15-dsh-harness-runbook.md`。

### 5.2 Claude Code CLI 配置（两平台一致）

**认证三选一**：

1. 交互登录：终端跑 `claude` 按引导登录 Anthropic 账号（官方端点）。
2. 环境变量指向兼容端点（自建网关/第三方 Anthropic 兼容 API）：
   ```bash
   # 写入 shellrc（Linux）或系统环境变量（Windows），Fenix Harness spawn 子进程时继承：
   export ANTHROPIC_BASE_URL="https://open.bigmodel.cn/api/anthropic"
   export ANTHROPIC_AUTH_TOKEN="<key>"    # 值即你的 LLM API key（任何提供商，key 本身与变量名无关）
   ```
3. `~/.claude/settings.json` 固化（Windows 为 `%USERPROFILE%\.claude\settings.json`）：
   ```json
   { "env": { "ANTHROPIC_BASE_URL": "https://open.bigmodel.cn/api/anthropic",
              "ANTHROPIC_AUTH_TOKEN": "<key>" } }
   ```

> 可选：cc-switch 是第三方的 provider 管理器（自带数据库）。Fenix Harness 的 cc-import 插件
> （dsh 手册 §3）能把 cc-switch 里的 provider 一键导入 dsh web Models 页，用它可让两个
> harness 共享同一份端点配置，不用各自维护。

**验证门 D-claude**：

```bash
claude --version                       # 版本号可打印
claude -p "reply with exactly: ok"     # headless 一问一答冒烟（认证+端点全链）
```

### 5.3 Fenix Harness 项目侧接入

```yaml
# <项目>/.fenix/config.yaml：显式声明（缺省即 claude，写明以免歧义）
agent:
  harness: claude
  # dsh 通道补充键 agent.dsh_api（v0.1.9 实测勘误 B3，两通道都写无害，claude 通道忽略）：
  # provider 链 baseurl 含 /anthropic（Anthropic 原生端点）时 MUST 设
  # anthropic-messages，否则 dsh 以 OpenAI 请求形状打 Anthropic 端点（校验告警 +
  # TRANSPORT 断流 0 轮即死）。可选值：anthropic-messages / openai-completions
  # （缺省空 = openai-completions，线协议归一口径见 harness/dsh_adapter.py）。
  # dsh_api: anthropic-messages
```

无更多配置：daemon 每轮 dispatch 直接 spawn `claude` 子进程（继承上面的环境变量），
运行期不经过 bundle/dsh。切到 dsh 通道前需先补装 dsh 侧章节（dsh 手册 §1–§8 + 本册 §7；按 §0
harness 面规则，claude 环境默认不装），装好后把该键改 `dsh`（热载生效）。若切到
dsh 且链端点为 Anthropic 形状，同步放开上面 `dsh_api` 注释行。

### 5.4 skills 与入口

- **CLI**：Claude Code 原生扫描 `~/.claude/skills/`，REPL 内按 "/" 即见
  `/fenix-new /fenix-status /fenix-setup …`（§4 安装的 8 个技能）。
- **web 面板**：Claude Code 通道没有 dsh web GUI；Fenix Harness 自己的 dashboard（§8）直接
  浏览器访问 `http://127.0.0.1:8787`（对外经 frp 等透传时用公网地址），
  这是 harness 无关的 Fenix Harness 原生 web UI。

## 6. 阶段 E：dsh web harness（profile 与 dsh-plugins 全家桶，仅 dsh harness 环境）

> **本节已整体迁移**至 dsh-plugins 仓库维护的 **[dsh 环境装配手册](https://raw.githubusercontent.com/fenixsoft/dsh-plugins/refs/heads/main/docs/install-dsh-plugins.md)**
> （网页版：[github.com/fenixsoft/dsh-plugins](https://github.com/fenixsoft/dsh-plugins/blob/main/docs/install-dsh-plugins.md)）。
> 迁移原因：插件清单与装配循环（构建/注册/型别分流/insert 条目）由插件仓
> `scripts/gen_plugin_docs.py` + `plugin-doc-sync` workflow 自动同步，新插件合并进
> dsh-plugins main 后数分钟内手册自动更新，不再依赖人工回改本册（消除跨仓漂移）。
>
> 原 §6x 编号 → dsh 手册章节映射（存量文档/会话中的旧引用按此换算）：
>
> | 本册原节号 | 内容 | dsh 手册章节 |
> | --- | --- | --- |
> | §6 头部（装配三件套说明） | profile 路径与装配机制 | §2 |
> | §6a | profile 判定（作用于现有环境） | §2 |
> | §6b | 获取 dsh-plugins 制品 + 验证门 E-build | §3 |
> | §6c | 注册进 profile workspace + desktop 分流 | §4 |
> | §6d | loader 条目（cordis.patch.yml insert） | §5 |
> | §6e | LLM provider 配置 | §6 |
> | §6f-0 | 生效时机 | §7 |
> | §6f | 重启验证门 E | §8 |
> | §10 插件排障行 / §11 dsh 卸载行 | 排障 / 卸载 | §9 / §10 |
## 7. 阶段 F：dsh headless 派发通道（dsh-bundle；仅 dsh harness 环境）

> 定位说明：`fenix` 是 headless 派发专用的**工作 profile**（无人值守执行走它），
> 你的桌面版 / `dsh web` **不会**显示它、也不因它改变；GUI 层的全部变化来自 dsh 手册 §2–§8。

> Fenix Harness 以无人值守 `dsh headless` 派发实现/验证工作（SPEC 实现、验证 Agent 全走此通道）。
> 当前 `agent.harness` 为 `claude` 时运行期不经过它，但 bundle **照常挂载**（§0 部署范围
> 声明）：日后切到 `dsh` 通道零重装，改一行配置热载即用（§5.3）。

```bash
# §3A 制品路径：dsh-bundle/dist 已预构建，下面整段构建步跳过，
# 直接验证后挂载（test -f 那行照跑）：
test -f <repo>/dsh-bundle/dist/index.js && test -f <repo>/dsh-bundle/dist/session-tidy-helper.mjs

# 仅 §3B 源码路径需要执行构建（dist/ 不入 git，package.json main/exports 指向 dist/）。
# cd <repo>/dsh-bundle && npm install --legacy-peer-deps
# ↑ bundle 目录内 npm install 仅作独立调试用：dsh 各子包 peer 区间不一致（cordis ~4.0.x vs ~4.1.x），
#   严格 npm 必 eresolve 失败；运行时链路经 plugin add 由 dsh 宿主解析 peer，不受影响。
# pnpm run build      # 产出 dist/index.js 等 11 个文件
# 无 pnpm 或后台无控制台环境 pnpm 挂死时，直接调 tsc：
#   node node_modules\typescript\bin\tsc -p tsconfig.json
#   node -e "require('node:fs').copyFileSync('dist/session-tidy-helper.js','dist/session-tidy-helper.mjs')"
Test-Path <repo>\dsh-bundle\dist\index.js    # PowerShell；Git Bash 用 test -f …，True 才继续

# fenix profile：首次 plugin add 自动创建（headless 同为出厂语义，不能用 --from-default-profile 拷贝）
# 版本门（v0.1.9 实测勘误 B4）：dsh > 0.2.2-rc.1（更高 rc/正式版）时首次 add 会被 bundle 内
# dsh-app-boot/dsh-tools 的逐字编译锚 peer（"0.2.2-rc.1"）拒（installation rejected …
# allow-version 提示），Fenix Harness 运行期版本门是下限制（≥0.2.2-rc.1 一律接手，§0 表），
# 安装期直接放行（rc.1 精确匹配机器无需此步）：
# DSH_HOME=~/.dsh dsh plugin --profile fenix allow-version fenix-dsh-bundle@0.1.0 --dsh-version <已装dsh版本> --accept-risk
DSH_HOME=~/.dsh dsh plugin --profile fenix add "link:<repo绝对路径>/dsh-bundle"
```

确认 `~/.dsh/profiles/fenix/package.json` 形如。⚠ **固定验证步（勿跳）**：`plugin add`
自动写 dependencies，但 **bundles 数组需人工核对**：dsh CLI 0.2.2-rc.1 实测只自动写入
`["@deepseek-ai/dsh-base", "fenix-dsh-bundle"]`，**不含 `@deepseek-ai/dsh-headless`**
（v0.1.5 实测仍复现）。核对命令（§10 也有）：

```bash
dsh --profile fenix --dump-config | grep headless   # 无输出 = bundles 缺行
```

缺行则手工补一行（该包随 dsh 安装分发，可直接解析；补后 `--dump-config` 应见 headless 层被 patch）：

```json
{
  "name": "dsh-profile-fenix",
  "private": true,
  "dependencies": {
    "fenix-dsh-bundle": "link:<repo绝对路径>/dsh-bundle"
  },
  "dsh": {
    "profile": {
      "bundles": [
        "@deepseek-ai/dsh-base",
        "@deepseek-ai/dsh-headless",
        "fenix-dsh-bundle"
      ]
    }
  }
}
```

bundles 核对命令化（勿肉眼比对；该核对同时覆盖 dsh 手册 §4 的 bundles 语义）：

```powershell
$b = (Get-Content "$env:USERPROFILE\.dsh\profiles\fenix\package.json" -Raw | ConvertFrom-Json).dsh.profile.bundles
if ($b -notcontains '@deepseek-ai/dsh-headless') { "需手工补 @deepseek-ai/dsh-headless（§7 已知 CLI 缺陷）" } else { "bundles OK" }
```

**模型三要素 patch（dsh 通道派发必需）**（v0.1.9 实测勘误 A1；≥本节所述 check_health 硬判据）：

> ⚠ **必须写入 fenix profile 的 `cordis.patch.yml`，这不是可选项**：`check_health()`
> 把 `--dump-config` 产物含 **`fenix-model-config` 条目**与 headless-runner 条目当作派发
> 前置硬判据，缺 patch 时 daemon 周期探针每 61 秒报「未挂载 fenix-dsh-bundle」且永不
> 恢复（车道 unhealthy → 派发 fail-fast）。仅「只挂载 bundle、从不经 dsh 通道派发」时
> 才可省略。provider/baseURL/apiKeyEnv/model/api 五键缺一不可。
> **无需向用户索要 key**≠无需 patch：无链分配时 spawn 不写 patch，但健康门仍要求
> fenix-model-config 条目在 profile patch 内（值为占位/默认档即可派发健康）。
>
> ⚠ **出厂 `cordis.patch.yml` 是 `[]`（flow 空数组，v0.1.9 实测勘误 C2）**：不能在
> 空数组后面直接 append 块条目（YAML 解析炸：`YAMLException: end of the stream or a
> document separator is expected (6:1)`）。**整文件重写**为下面的块序列形态，勿做追加。

```yaml
- id: fenix-model-config
  config:
    model:
      provider: fenix-gateway        # 路由名（任取）
      baseURL: https://open.bigmodel.cn/api/anthropic
      apiKeyEnv: LLM_API_KEY             # 中性名；仅显式链/手工调试形态需要
      model: glm-5.3-flash
      api: anthropic-messages        # Anthropic 兼容端点必配（缺省 openai-completions）
- id: agent-default-model
  config:
    provider: fenix-gateway          # 与上面 model.provider 同名
    model: glm-5.3-flash
```

**验证门 F**：

```bash
# 手工调试可先 --patch 指定模型三要素（Fenix Harness spawn 侧自动渲染，无需手工时省略此参）：
dsh --profile fenix --patch <模型patch.yaml> "say ok"
# 三标记检查（v0.1.9 实测勘误 B5：真实派发前置门 check_health 的判据是
# fenix-model-config + headless 两标记，加上 bundle 本体共三标记，只查 fenix
# 一词会被 fenix-gateway 等字样带过，弱于真门）：
dsh --profile fenix --dump-config | grep -c "fenix-dsh-bundle\|fenix-model-config\|headless"   # =3 才过门
dsh --profile fenix "say ok"                        # headless 一问一答冒烟
# PowerShell 临时注入 key（Git Bash 用 export LLM_API_KEY=<值>）：
#   $env:LLM_API_KEY = "<值>"
```

> **PowerShell 门 F 判读（勿按退出码）**：`| Select-String fenix | Select-Object -First N`
> 截断管道会提前终止原生命令，`$LASTEXITCODE` 变 **-1**（v0.1.5 实测），输出内容完全
> 正确也会误报失败。PowerShell 判读以输出内容为准（三标记全真才过门，勘误 B5）：
>
> ```powershell
> $dump = dsh --profile fenix --dump-config 2>&1 | Out-String
> $ok  = $dump -match 'fenix-dsh-bundle'
> $ok  = ($dump -match 'fenix-model-config') -and $ok
> $ok  = ($dump -match 'headless') -and $ok
> if ($ok) { 'gate F dump-config OK' } else { 'gate F FAIL（缺 bundle/patch/headless 之一，回 §7 补装）' }
> ```

> **headless 凭据解析与 key 的正确存放**：Fenix Harness 派发 headless 时按项目
> `.fenix/config.yaml` 的 `llm.providers`（含字面 **`apikey`** 字段，gitignored 文件形态）
> 渲染 spawn 侧配置：**这是 key 的首选存放处**，无需环境变量。仅当你绕过 Fenix Harness 手工
> 调试 `dsh --profile fenix "say ok"` 时，才需要临时给 `apiKeyEnv` 指名的变量（中性名
> `LLM_API_KEY`）export 值；daemon/NSSM 无人值守形态经 `AppEnvironmentExtra` 注入同名变量。
> `~/.dsh/.credentials.yaml` 凭据库**仅对交互式 GUI 通道生效**，headless 车道不读它。
> （v0.1.9 实测勘误 B6：dsh CLI 0.2.2-rc.5 在 headless 凭据缺失时报错文案引导
> "store through the credentials service"，**headless 形态勿按该文案走**，凭据库存了
> 也读不到；按上文首选序：项目 `config.yaml` `apikey` → `apiKeyEnv` 环境变量。）

## 8. 阶段 G：项目内初始化与常驻 daemon（harness 无关）

```bash
mkdir -p ~/myproj && cd ~/myproj
fenix-init . --name myproj --type web     # 生成 .fenix 骨架（skills 链接/命令基线）
```

> **GBK 控制台显示注记**（v0.1.5 实测）：fenix-init 的中文/✓ 输出在 GBK 代码页下显示为
> 乱码，**结构判读以退出码 + `Get-ChildItem -Force` 为准**（乱码是显示问题非功能问题）；
> 自动化脚本执行前先 `chcp 65001` 可一并消除。

常驻 daemon（任务调度/看护）由 fenix 自身安装，与 harness 选择无关，两平台形态不同：

> **Windows UAC 批量提权提示**：NSSM 服务安装/启动需要管理员令牌。若用"以管理员身份运行"的
> PowerShell 一次性打开会话再执行本节全部命令（`pal.install_unit` / `nssm` / `Get-Service`），
> 整个阶段 G 只触发**一次** UAC 弹窗；逐命令双击运行则每条都弹。自动化/agent 环境先确认
> 当前 shell 已是提权态（`whoami /groups | findstr S-1-16-12288` 有输出 = High Mandatory Level）。

| | Linux | Windows |
| --- | --- | --- |
| 承载 | systemd user unit（`core/systemd_hosting.py` 自动安装 enable --now） | NSSM 服务 `fenix-harness-<名>-<8位hex>`（`pal.install_unit` 返回 JSON 的 `unit` 字段为准） |
| 前置 | systemd user session 可用（WSL1 不支持，用 WSL2） | §4b 已装 NSSM 且在 PATH |
| 操作 | 会话内 `/fenix-setup`（或 `pal.install_unit(root)`） | 同左（NSSM 缺失时驱动显式报错） |
| 服务核查 | `systemctl --user status fenix-harness-<name>` | 服务名带 hash 后缀：`Get-Service *fenix-harness*` 先列实际名（或取 `pal.install_unit` 返回 JSON 的 `unit` 字段），再 `nssm status <实际名>`（态 4=RUNNING；判态用 SCM/`Get-Service`，勿正则解析 NSSM 输出（它原生 UTF-16LE） |

> **daemon ≠ dashboard**：daemon 只负责任务调度看护，服务 Running 后 8787 **并不监听**：
> dashboard 是独立进程（下方 `fenix_dashboard.py --serve`），需另行常驻
> （Windows 无人值守可再建一个 NSSM 服务跑 dashboard，AppDirectory=仓库根。v0.1.9
> 实测勘误 A4：**Application 必须直指 python.exe 全路径**，勿写 `py -3 ...`，py
> launcher 的关联注册在 HKCU（用户级 Python），LocalSystem 下报
> `No installed Python found!` → 服务 SERVICE_PAUSED）：
>
> ```powershell
> $py = (Get-Command python.exe).Source      # 解释器真身（勿经 py launcher）
> nssm install fenix-dashboard "$py"
> nssm set fenix-dashboard AppDirectory "<repo绝对路径>"
> nssm set fenix-dashboard AppParameters "<repo绝对路径>\bin\fenix_dashboard.py --serve"
> nssm start fenix-dashboard
> ```
> ⚠ `nssm set AppStdout/AppStderr` 指向日志文件前，**必须先确保其父目录存在**，
> 因为 NSSM 不递归创建目录，目录缺失时服务安装成功但立即停止且**零日志**（排障最坑的形态）。
> 提示：fenix-init 已创建的是 `<项目>\.fenix\logs\`（骨架固定布局，项目根**没有** logs/）；
> 服务日志指向 `.fenix\logs\` 可免预建，指向其他位置（含项目根）必须先
> `New-Item -ItemType Directory -Force <日志目录>`。
>
> 不走 `/fenix-setup` REPL 的无人值守 daemon 等价安装（Windows 实测可用）：
>
> ```bash
> py -3 -c "import sys,json; sys.path.insert(0,r'<repo>'); from core.platform.win32 import install_unit; print(json.dumps(install_unit(r'<项目绝对路径>', env={'PATH': r'<服务 PATH 最小集>', 'DSH_HOME': r'C:\Users\<你>\.dsh', 'PYTHONUTF8': '1'})))"
> ```
>
> **`PYTHONUTF8=1` 应进服务环境最小集**（v0.1.9 实测勘误 B2 文档面）：zh-CN（代码页
> 936/GBK）机器上 daemon 与其 Python 子进程按 GBK 解码 UTF-8 产物（--dump-config 含
> 中文）会炸 reader 线程；Fenix Harness ≥ 下个发布版 check_health 已治本（显式 utf-8 解码），
> 但存量版本与其他 Python 子进程仍受益于该环境变量，NSSM 形态手工补：
> `nssm set <name> AppEnvironmentExtra "PYTHONUTF8=1"`（或并入上面 `env=` 一步到位）。
>
> **`env=` 一步到位（推荐，消除裸 PATH 首启窗口）**：`install_unit(root, env={...})`
> 直接把服务环境以 REG_MULTI_SZ 形态合并写入 `AppEnvironmentExtra`（同键覆盖、异键
> 保留），服务**首次启动前**环境即在位，不再出现"装完到手工写环境之间 daemon 以裸
> PATH 跑约 1 分钟 + `[harness-cli-unavailable]` 告警"的窗口（v0.1.4 实测 item 8）。
> 缺省调用 `install_unit(root)`（不传 `env`）也已**默认注入调用者 `USERPROFILE`**
> （§8 必做项的机制层收口；显式 `env` 同名键以显式值优先），`env=` 仍推荐补服务
> PATH 最小集与 `DSH_HOME` 等安装形态决策项。
> 返回 JSON 附 `env_defect`（服务 PATH 视角解析 claude/git 的自检明细，空列表=全解析
> 成功；非空=缺件预警，按提示补目录后 `nssm restart`）与 `userprofile_skip`
> （非空=缺省 USERPROFILE 注入被跳过的人读提示）。幂等重跑（already=True）也
> 会做该自检。

**Windows 服务化部署（SYSTEM 账户隔离坑，服务化必读）：**

- **服务环境 USERPROFILE 注入（必做；v0.1.5 真机实证的漂移根因）**：LocalSystem 服务的
  `USERPROFILE` 由 SCM 提供为 `C:\WINDOWS\system32\config\systemprofile`（非安装者 home）：
  服务内 `Path.home()` 漂移到 systemprofile，用户级配置（`%USERPROFILE%\.fenix\config.yaml`）
  实际存在却报「不存在」（设置页误显「表单为默认值」；提示文案已附实际解析路径可一眼确认漂移）。
  **`pal.install_unit` 已默认注入调用者 `USERPROFILE`**（安装时刻解析真实 profile，缺省调用
  即正确，无需额外步骤；显式 `env=` 同名键仍可覆盖；返回 JSON `userprofile_skip` 非空＝跳过
  提示：安装调用者本身已在服务上下文运行（应改由交互式管理员会话执行安装），或已装服务为
  非 LocalSystem 专用账户（SCM 已提供该账户真实 profile，注入安装者 profile 反成覆写））。
  手工 nssm 路径（不经 `install_unit`）**必须**在服务首启前把 `USERPROFILE` 并入
  `AppEnvironmentExtra` 并 `nssm restart`（写法见下方环境变量条）。存量部署（本修复前安装、
  未注入）补救一键命令（读改写合并，不动既有条目）：
  ```powershell
  $svc = (Get-Service *fenix-harness* | Select-Object -First 1).Name          # 实际服务名
  $p = "HKLM:\SYSTEM\CurrentControlSet\Services\$svc\Parameters"
  $cur = (Get-ItemProperty $p -Name AppEnvironmentExtra -ErrorAction SilentlyContinue).AppEnvironmentExtra
  $cur = @($cur | Where-Object { $_ -notmatch '^USERPROFILE=' })       # 旧 USERPROFILE 条目清除
  Set-ItemProperty $p -Name AppEnvironmentExtra -Type MultiString -Value ($cur + "USERPROFILE=$env:USERPROFILE")
  nssm restart $svc                                                    # 必须重启（SCM 仅启动时读环境块）
  ```
  幂等重跑 `pal.install_unit` 同效：already 路径按 read-modify-write 合并语义只补缺键、
  既有条目保留。
- **dashboard registry**：服务跑 LocalSystem 时读的是
  `C:\Windows\System32\config\systemprofile\.config\fenix-harness\dashboard.yaml`，
  与交互用户 `--add-project` 写的主目录配置不同 → `/api/projects` 返回空。
  处置：把用户侧 dashboard.yaml 拷到 systemprofile 同路径并重启服务；
  或 `nssm set <name> ObjectName .\<你的用户>` 让服务以交互用户身份运行。
  ⚠ 这是**持续同步**不是一次性拷贝：以后每次 `--add-project` 都要重新同步
  （或让服务跑交互用户身份，一劳永逸）。
- **skills 目录**：服务化后 `fenix-skill-provider` 扫描的是**服务账户**的 `~/.claude/skills`（空）
  → GUI "/" 菜单无 /fenix-*。处置：junction 对齐
  `cmd /c mklink /J "C:\Windows\System32\config\systemprofile\.claude" "C:\Users\<你>\.claude"`。
- **环境变量**：服务的 `DSH_HOME` 等显式注入。⚠ **PowerShell 直接调
  `nssm set <name> AppEnvironmentExtra "K1=V1" "K2=V2"` 的多参数形态有引号坑**：
  多个参数会被收进单个 REG_MULTI_SZ 元素、以字面 `\0` 分隔存储（PATH 值以反斜杠
  结尾时还会吞闭合引号），NSSM 运行时能拆所以"碰巧能用"，但注册表形态错误、难审计。
  **推荐直接写注册表（元素边界确定）**：
  ```powershell
  Set-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Services\<svc>\Parameters" `
    -Name AppEnvironmentExtra -Type MultiString `
    -Value @("USERPROFILE=C:\Users\<你>", "DSH_HOME=C:\Users\<你>\.dsh", "PATH=<服务 PATH 最小集，见下一条>")
  ```
  （`USERPROFILE=C:\Users\<你>` 为**必做项**，见上方第一条，LocalSystem 服务
  USERPROFILE 漂移的用户级配置根因；`install_unit` 缺省已注入，本手工块适用于
  不经 install_unit 的部署。）
  改完**必须 `nssm restart`**（NSSM 仅在启动时读环境）。如走环境变量兜底，key 同法注入
  `LLM_API_KEY=<值>`；首选仍是项目 config.yaml 的 apikey 字段。
  > 注：新装服务**优先用上方 `install_unit(root, env=...)` 一步到位**，无需本手工块；
  > 本块适用于**已装服务的补配/审计**（或需要非 install_unit 覆盖的注册表细粒度控制）。
- **服务 PATH 最小集（v0.1.1 实测最先撞上的坑）**：服务（LocalSystem）进程 PATH 必须能以
  **`.exe` 形态**解析 `claude`（npm shim 是 .cmd，裸名 spawn 会 `WinError 2`，真身 exe 在
  `$env:APPDATA\npm\node_modules\@anthropic-ai\claude-code\bin`），且必须含
  `C:\Program Files\Git\cmd`（worktree/autostash 全依赖 git；缺失时日志只有
  `git unavailable: [WinError 2]`，不易联想到 PATH）。最小集模板：
  `claude 真身 bin 目录 + npm + nodejs + Git\cmd + FenixHarness\bin + nssm + Python + System32 基线`。
  dsh 通道追加 npm 全局目录本身（dsh 只有 `.cmd`/`.ps1` shim、无真身 exe；Fenix Harness ≥ 下个
  发布版 check_health 与 dispatch 同走 `resolve_harness_executable` 解析单源，`.cmd` 可
  解析，v0.1.9 实测勘误 B1 治本前 check_health 裸名 spawn 必 `WinError 2`）。
  自检（以服务同 PATH 验证解析，全部应有输出）：
  ```powershell
  $svcPath = "<上面模板拼出的 PATH 值>"
  powershell -Command "`$env:PATH='$svcPath'; (Get-Command claude).Source; (Get-Command git).Source"
  ```
- **install_unit 报「需要 NSSM: nssm.exe 不可用」**：刚装完 NSSM/改完 PATH 时，当前进程
  仍持旧 PATH（PATH 变更仅新进程生效），先 `$env:PATH += ';C:\tools\nssm'` 或用全路径重试。
- **服务化前确认 Python 对 SYSTEM 可见**：服务跑 LocalSystem，若 python.exe 或依赖包
  落在用户 site（`%APPDATA%\Python\...`），服务会 ModuleNotFoundError 秒退（日志可能为空）。
  处置：依赖装系统级/解释器目录，或 `nssm set <name> AppEnvironmentExtra "PYTHONPATH=<用户site路径>"`。

dashboard 就绪验证（Fenix Harness 原生 web UI，两 harness 共用；dsh web 里由 bridge 反代嵌入）：

```bash
python3 <repo>/bin/fenix_dashboard.py --serve   # 默认 127.0.0.1:8787
curl -s http://127.0.0.1:8787/api/projects      # 返回 JSON 即通
```

## 9. 端到端验收清单（通用门必过；harness 门按所装通道）

### 9.0 框架可执行实测：真实创建 myproj（必做）

验收不是对着清单打勾：先真实建一个项目跑通闭环（路径任选，下称 `<work>`；Linux/macOS
用 `python3`，Windows 用 `py -3`；下述命令在 Git Bash / bash 中执行，PowerShell 自行换
`Select-String` 等价形态；判读注意见门 F 的 PowerShell 退出码告诫 §7）。

> **冒烟 SPEC tasks 写法提示**（v0.1.5 实测 A-7）：tasks 里不要把「运行 `<别名> -m
> unittest`」绑死某个解释器写成独立勾选任务，worktree 子进程环境首次未解析别名时实现者
> 会申报 partial 烧重试预算。写法：任务描述声明等价回退（"`py -3` 或 `python` 任一解释器
> 全绿即可"），或把验证并入实现任务不单列。
>
> **`--add-project` 幂等语义**（自动化判读）：项目已注册时输出提示且 **exit 1**；以输出
> 文本判读，勿按退出码（fenix-init 后项目常已被自动发现，重复 add 即触发）。
>
> **冒烟派发是否需要 LLM key（按通道三态判）**（v0.1.9 实测勘误 A2）：
> ① **claude 通道：天然免 key**，headless 直接用 harness 认证（登录态/env）；
> ② **dsh 通道 + 项目 config.yaml 显式 provider 链（含 `apikey` 字段）：免问**：
> 派发走链内凭据；
> ③ **dsh 通道 + 全新 fenix profile（无链分配，回落 profile 默认档）**：默认档路由的
> provider（如 deepseek-official）无凭据可回落 → spawn 报 `MISSING_CREDENTIAL` exit 1。
> 此形态**必须**先满足其一：profile patch 的 `apiKeyEnv` 指名的环境变量在**真实
> spawn 环境**（服务化为 NSSM SYSTEM 环境）中存在；或项目 config.yaml 显式链含
> `apikey`。只有走到 ③ 且失败时才向用户索要 key，其余形态安装期问 key 属多余打断。

```bash
cd <work>
fenix-init . --name myproj --type web          # 生成 .fenix 骨架（config.yaml/STATE.md + core/bin/tests 链接）
# Windows 注意：fenix-init 不代建 git 仓库，如需版本化自行 git init + 首提交
# 骨架链接位于 .fenix/ 下且带隐藏属性，核验用 Get-ChildItem -Force（bash: ls -la），
# 项目根直接 ls 看不到 bin/core 不代表失败
python3 bin/fenix_dashboard.py --serve &       # Linux/macOS（项目根有 bin 链接）
# Windows（PowerShell，验证完顺手关掉）：
#   $d = Start-Process py -ArgumentList '-3',"<repo>\bin\fenix_dashboard.py",'--serve' -PassThru -WindowStyle Hidden
#   Start-Sleep 3; (Invoke-WebRequest http://127.0.0.1:8787/api/projects).StatusCode   # 200 即框架可执行
#   Stop-Process -Id $d.Id
#   （Git Bash 等价：py -3 <repo>/bin/fenix_dashboard.py --serve &  +  curl）
sleep 3 && curl -s http://127.0.0.1:8787/api/projects   # 返回 JSON 且含 myproj 即框架可执行
```

GUI 内最后一步闭环：输入框 `/fenix-new "冒烟测试"` → 创建 SPEC（`spec/` 下出现目录、
STATE.md 注册该 SPEC）→ daemon 存活（`<work>/myproj/.fenix/fenix-harness/` runtime 有 pid 且进程在）。
全过 = fenix 框架在本机可执行，继续逐项验收。

> **若冒烟 SPEC 走到 blocked**（首轮派发连败冻结/arbiter 告警）：先看
> `.fenix/logs/fenix-harness.log` 是否有 `WinError 2` / `harness 不在当前 PATH` 字样：
> 那是**服务环境问题**（§8 服务 PATH 最小集：claude 真身 exe 目录 / Git\cmd），
> 修好后用 §10 的解冻命令重派；不要先怀疑 harness 选型或 LLM 凭据。
>
> **SPEC done 后出现 `[push_failed — 已停止自动重试]`？**（v0.1.4 实测 item 5）验收
> 仓库没配 origin remote 时，done 生命周期的自动 push 会按退避重试 3/3 耗尽并把该
> 标记写进 SPEC error 字段；**status 仍为 done、dashboard problems 不计数，属验收
> 环境预期行为而非框架缺陷**。想消掉：`git remote add origin <url>` 配个远端；
> 纯本地验收可无视。

**通用（两 harness 都验）**：

- [ ] `node --version` ≥ 24；`python3 --version` ≥ 3.10；`claude --version` 可执行
- [ ] 项目内 `/fenix-setup`：daemon 服务 RUNNING（systemctl / nssm status）
- [ ] dashboard 8787 `curl /api/projects` 返回 JSON
- [ ] `/fenix-new "冒烟测试"` 能创建 SPEC（实际走当前 `agent.harness` 指向的通道）
- [ ] （Windows）`nssm version` 输出 2.24 或 2.24-101+；`LongPathsEnabled` = 1；`py -3 -c "import win32api"` 不报错

**Claude Code harness（§5）门**（走 §5 的 claude 环境必验）：

- [ ] `claude -p "reply with exactly: ok"` 冒烟通过（认证/端点全链）
- [ ] claude REPL "/" 菜单含全部 `/fenix-*` 条目
- [ ] `.fenix/config.yaml` `agent.harness: claude`（或缺省）

**dsh web harness（dsh 手册 §1–§8 + §7）门**（走 dsh 环境必验；GUI 层逐项细则见 dsh 手册 §8）：

- [ ] `dsh --version` 打印版本号（非空；最新稳定版）
- [ ] `dsh --profile fenix --dump-config | grep fenix` 非空（bundle 挂载）
- [ ] **重启后的现有 GUI**（桌面版 / `dsh web`）："/" 菜单含全部 `/fenix-*` 条目
- [ ] **重启后的现有 GUI** 侧栏出现 Fenix 面板（dashboard-bridge）

## 10. 故障排查速查

> dsh 插件侧排障（loader 无变化/插件样式未生效/loopback-trust/版本门 allow-version/from-default-profile/desktop profile/免构建语义/session-grouper 钉版）已迁至 [dsh 手册 §9](https://raw.githubusercontent.com/fenixsoft/dsh-plugins/refs/heads/main/docs/install-dsh-plugins.md)，本表只保留框架与环境侧。

| 症状 | 根因 | 处置 |
| --- | --- | --- |
| GitHub Release 下载断流/超时（国内网络常见，`Invoke-WebRequest`/`curl` 反复中断） | Release 资产走 S3 重定向链，直连不稳 | §3A 命令已内置镜像优先（ghfast.top）+ 官方直连回退；两条路都失败时换备用镜像 `https://ghproxy.net/https://github.com`（大文件慢，仅备用）或 codeload tarball（§3A 注记）；代理只加速传输，**sha256 校验（§3）必须仍用官方 `.sha256` 文件比对，不得省略**；gh-proxy.com 已于 2026-10-13 停服勿用。v0.1.9 实测勘误 C4：PowerShell 勿用 `Invoke-WebRequest` 下载（直连挂死 `-TimeoutSec` 不中断传输），统一 `curl.exe --connect-timeout 20 --max-time 600`；先比文件 `Length` 与 GitHub API `assets[].size` 再算 sha256（截断残片凭尺寸即可识别） |
| `claude -p "reply with exactly: ok"` 长时间无输出、看似挂死 | key 未配置时 claude CLI 回退进入**交互认证界面**，headless 下表现为挂起（§5.2 未完成） | Ctrl+C 终止 → 按 §5.2 配置 key 后重跑；自动化环境先 `claude -p` 前置检查环境变量是否在位 |
| 安装器 `[FAIL] missing: claude` | claude CLI 是安装硬门（两 harness 都要） | `npm i -g @anthropic-ai/claude-code` |
| `claude -p` 报认证失败 | `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN` 未导出或未登录 | §5.2 三种方式之一补齐；Fenix Harness spawn 继承的是 shell 环境变量 |
| claude REPL "/" 无 `/fenix-*` | skills 未装（§4 验证门应=8） | 重跑安装器；`ls ~/.claude/skills/` |
| headless 车道 `MISSING_CREDENTIAL` exit 1 | ①bundle 被 peer 版本校验跳过；②harness 环境自身没有可用的 LLM 配置（profile 默认档解析不到 provider） | 先确认 harness 环境（GUI 设置页/凭据库）已有可用模型配置；仍需 headless 显式链时：项目 config.yaml `apikey` 字段（首选）或 `LLM_API_KEY` 环境变量兜底 |
| 配了 `agent.harness: dsh` 但派发 fail-fast | bundle 未挂载/版本不在白名单/实例不健康 | 设计如此（不静默回退）；按报错修链路或临时 `harness: claude` 止血 |
| Fenix 面板 502 | 上游 dashboard 未启动 | `python3 bin/fenix_dashboard.py --serve` |
| （Windows）daemon 间歇 FATAL `[WinError 3] …\node_modules\…` | 长路径未开启 | `LongPathsEnabled=1` 后重启进程 |
| （Windows）服务 `SERVICE_PAUSED` | NSSM 对秒退应用节流；多为 AppParameters/参数表错误 | 读 NSSM 日志定位；判态用 `Get-Service` 勿正则 NSSM 输出（UTF-16LE 乱码） |
| （Windows）skills 装成 copy 形态 | symlink 权限不足降级 | 开发者模式/管理员重跑安装器刷新 |
| （Windows）git/curl/IWR 统一报 `SEC_E_NO_CREDENTIALS (0x8009030E)` 或 curl (35) | schannel 客户端凭据损坏 | `git config --global http.sslBackend openssl`；下载类操作改非 schannel 客户端（node fetch/浏览器） |
| `npm install -g` 长时间无输出 | registry.npmjs.org 不可达 | 切 npmmirror（§1）后重试 |
| `fenix_spec.py status` 报 `Schema file not found: ...\schemas\spec-driven\schema.yaml`（`new` 却成功） | v0.1.0/v0.1.1 制品打包漏 `schemas/` | 按 §3A 注记从 codeload tarball 补齐 `schemas/`（`vendor/` 同法）；**或升级 ≥ v0.1.2**（打包清单断言已含） |
| daemon 日志 `git unavailable: [WinError 2]` / SPEC 快速连败冻结、error 仅「结果文件未产出」 | 服务 PATH 缺 `Git\cmd`（或 claude 真身 exe 目录），spawn/工作树操作确定性失败 | 按 §8「服务 PATH 最小集」补齐后 `nssm restart`，再解冻重派（下条） |
| SPEC 卡 blocked/frozen 需重派 | 冻结保护（连败熔断） | `py -3 -c "import sys; sys.path.insert(0,'.fenix'); from pathlib import Path; from core.state_machine import StateMachine; sm = StateMachine(Path('.fenix/STATE.md'), None); print(sm.unfreeze_spec('<spec>', status='ready'))"` |
| pip 装包 403（index 可达、wheel 被拒） | 第三方 pip 镜像劣化 | 逐命令 `-i https://mirrors.aliyun.com/pypi/simple/` 或 `-i https://pypi.org/simple` 覆盖（自动化可 setx FENIX_PIP_INDEX_URL） |
| install.ps1 中途 exit 1，stderr 是 pip 的 WARNING | 无控制台环境 stderr→ErrorRecord + EAP=Stop | 先手工 pip 装 deps（§4b 自动化注记）再跑安装器 |
| `fenix-init` 报 `can't open file 'C:\????\...'` | 安装路径含非 ASCII | 迁移纯 ASCII 路径（§4b 硬性要求）重跑安装器 |
| dashboard 构建大量 `Access is denied`（esbuild-* 临时文件） | 无控制台环境 esbuild 服务进程句柄不释放 | `config/config.ts` 设 `jsMinifier: 'swc'` 并 `npm i @swc/core` |
| daemon 服务 Running 但 8787 不监听、面板 502 | dashboard 是独立进程（§8 注记） | 另行常驻 `python bin\fenix_dashboard.py --serve` |
| 服务化 dashboard `/api/projects` 返回空 | LocalSystem 读 systemprofile 配置 | §8「Windows 服务化部署」对齐 |
| （Windows 服务化）设置页提示「用户级配置文件不存在，表单为默认值」，文件实际存在 | 服务进程 `USERPROFILE` 漂移：LocalSystem 由 SCM 提供 `C:\Windows\System32\config\systemprofile`，用户级配置按错误 home 解析报缺失 | 提示已附实际解析路径（`path`），路径落在 `system32\config\systemprofile` 即漂移实锤；重跑 `pal.install_unit`（已默认注入调用者 USERPROFILE，幂等合并只补缺键）或按 §8「存量部署补救一键命令」注入后 `nssm restart`；无法重跑安装时服务环境注入 `FENIX_HOME=<真实用户 home>`（home 替代语义逃生口，用户级配置改按 `<FENIX_HOME>\.fenix\config.yaml` 解析） |
| 服务化 GUI "/" 菜单无 /fenix-* | 服务账户无 `~/.claude/skills` | §8「Windows 服务化部署」junction 对齐 |
| install.ps1 一串 `Unexpected token` ParserError | UTF-8 无 BOM 在中文区域 PS5.1 下被按 ANSI 读 | 见 §4b 编码告诫（repo 脚本带 BOM；自建副本需补 BOM 或用 pwsh） |
| `pnpm run build`（dsh-bundle）无控制台环境挂死无输出 | pnpm 层挂起 | 直接 `node node_modules\typescript\bin\tsc -p tsconfig.json`（§7） |
| dashboard 裸进程退出（轮询场景几分钟内即死），stderr 有 `ConnectionResetError [WinError 10054]` | 简单 HTTP server 把客户端连接重置当致命异常（非偶发，很快发生） | **一律 NSSM 服务化运行**（§8）；裸进程仅限临时调试 |
| 服务 install 成功但立即停止（EventLog 7031）、AppStdout 日志文件从未创建 | 日志父目录缺失（NSSM 不递归建目录） | 先 `New-Item -ItemType Directory -Force <日志目录>` 再 Start-Service |
| `install_unit` 返回 ok:true 但同进程 stderr 有 sc query 探测告警/编码 traceback | 探测瞬态噪音 | 以返回 JSON `ok` 字段 + `Get-Service` 为准，噪音可忽略（重跑幂等） |
| daemon 日志 `V2 dev-server launch failed … module 'os' has no attribute 'getpgid'` | `os.getpgid` 为 POSIX-only，Windows 必触发 | **v0.1.5 起已修**（平台守卫）；老版本制品属预期降级（测试回退 8787 端口），非故障 |
| daemon 日志 `harness claude 未分配 provider 链，回落 harness 默认配置` | §5.2 设计：claude 通道用 harness 自身配置（env/凭据库），不经 provider 链 | 设计行为，非配置缺失；无需处置 |
| daemon 首启 event_bus 数条 `STATE.md 读出空段（可能被外部截断/清空）` | Windows 读侧撕窗（AV/索引器/SMB 抖动） | **v0.1.5 起有撕窗守卫**（重试 3×30ms）；偶发属瞬时噪音忽略，持续出现才排查磁盘/AV 干扰 |
| `npm install` 报 `network aborted` | npmjs 直连不稳 | 命令行加 `--registry=https://registry.npmmirror.com`（逐命令，免改全局） |
| git clone 报 `curl 56 schannel: server closed abruptly` / `early EOF` / `invalid index-pack output` | schannel + 代理链路不稳 | `git -c http.sslBackend=openssl clone --depth 1 <url>`（逐命令，免改全局） |

## 11. 卸载

> dsh 插件与 dsh 运行时整体的卸载步骤已迁至 [dsh 手册 §10](https://raw.githubusercontent.com/fenixsoft/dsh-plugins/refs/heads/main/docs/install-dsh-plugins.md)。本节只列 Fenix Harness 侧组件：

- dsh-bundle：`dsh plugin --profile fenix remove fenix-dsh-bundle`；
- Claude Code：`npm uninstall -g @anthropic-ai/claude-code` + 删 `~/.claude/`（注意 Fenix Harness skills 也在其中，若仅弃用 claude 通道而保留安装门，则只改 `agent.harness` 不卸 CLI）；
- Fenix Harness skills：删 `~/.claude/skills/fenix-*` 对应链接；copy 形态直接删目录；
- daemon：Linux `systemctl --user disable --now fenix-harness-<name>`；Windows `Get-Service *fenix-harness*` 列实际名（含 8 位 hash 后缀）后 `nssm stop <实际名> && nssm remove <实际名> confirm`。

## 12. 更新与版本演进（add-auto-update）

> 已按 §1–§8 完成初装的**制品形态**用户（框架根有 `VERSION` 文件）无需重走整本手册：
> 框架自带自动更新引擎，周期检查新版本、一键应用、失败自动回滚。源码形态（git clone）
> 用户不参与自动更新，升级请在框架目录执行 `git pull`（见 §12.5）。
>
> 升级动作序列、数据迁移原则与手动回退的汇总视角见[升级与迁移](runbooks/19-upgrade-migration.md)（runbook，含与 FAQ、更新排障的互链）。

### 12.1 工作方式（周期检查 → 提示 → 确认应用）

- **检查（自动）**：daemon 挂载低频周期检查（默认每 24 小时一次、启动后约 5 分钟首检），
  读本地 `VERSION` 并查询 GitHub `releases/latest`（Fenix Harness 公开仓匿名直查；dsh-plugins
  匿名先行、401/404 时回退本机 gh CLI / git credential 凭证，只读使用、不落盘 token）。
  检查结果持久化在框架级共享状态 `~/.fenix/update/status.json`（多项目 daemon 幂等共享）；
  失败静默留存原因并按指数退避重试（1h/2h/4h…封顶检查间隔），绝不告警轰炸。
- **提示与确认（手动半步）**：Dashboard 配置页「自动更新」页签（2026-11-28 自运维页迁入）
  展示框架/插件当前版本、远端最新版本、最近检查时刻与形态标识；存在更新时出现「一键更新」按钮，**点击并二次确认后**
  才执行（半自动边界：检查自动、应用显式触发）。
- **应用（一键）**：下载 Release 制品 + sha256 强校验 → 解压到框架同级 staging 并按制品
  完整性清单断言 → 存在在飞 run 时拒绝执行（等 run 完成再试）→ 停全部服务化进程
  （各项目 daemon unit + dashboard unit）→ 旧框架目录保留为同级 `fenix-harness.old-<时间戳>`
  回滚副本 → staging 原位就位（**框架根路径不变**，既有项目 `.fenix/` 骨架与 skills 软链
  全部继续有效）→ 按逆序拉起全部服务。用户级 `~/.fenix/config.yaml` 与项目 `.fenix/`
  骨架零改写。dsh-plugins 同步更新：下载解压新版到旧插件目录同级 → 各 CLI 可管理
  profile 中 link: 指向旧目录的 fenix 插件自动重注册（非 fenix 插件零触碰；desktop
  profile 属桌面版专属，见 §12.4）。
- **配置**：`~/.fenix/config.yaml` 的 `update:` 段（`enabled` / `interval_hours` /
  `mirror`），详见帮助中心「配置参考」。

### 12.2 CLI 用法（无 Dashboard 的部署）

```bash
cd <框架根>
python3 bin/fenix_update.py check    # 同步检查并回写状态（0=有更新/成功，1=已是最新，2=失败）
python3 bin/fenix_update.py apply    # 触发一键更新（分离编排进程，受理即返）
python3 bin/fenix_update.py status   # 查看状态摘要（--json 输出完整状态）
```

编排进度与结果同样落在 `~/.fenix/update/status.json`（`apply` 段的阶段序列），审计留痕
在 `~/.fenix/update/audits.jsonl`。

### 12.3 版本门冲突（peerDependencies）

更新后若新插件与已装 dsh 版本门冲突，插件挂载失败会透出在更新结果中；**不做自动放行**，
按既有指引显式接受风险后重装：

```bash
dsh plugin --profile <P> allow-version <pkg>@<version> --dsh-version <已装dsh版本> --accept-risk
```

（同 dsh 手册 §4 版本门拦截口径；`enabled=false` 且 `fiberPhase=null` 的跳过项即此形态。）

### 12.4 desktop profile（桌面版）手动半步

dsh 桌面版的 `desktop` profile 由 Electron 应用专属管理，`dsh plugin` 对它硬性拒绝，
自动更新**不改写**该 profile，检出时更新页给出指引并提供**一键挂接按钮**（v0.2.20 起，
POST /api/update/desktop-rebind：把 desktop profile 内指向旧 `dsh-plugins-<tag>` 根的
link 重写到已就位的新版根 + `pnpm install` 重建 junction + exports 校验；非 fenix 插件
零触碰；旧版本根保留）。点击挂接后**完全退出桌面版（含托盘）再启动**加载。仍偏好手工
装配的按 dsh 手册 §4「desktop profile（桌面版）专用装配路径」操作；桌面版自带升级通道
可用时亦可走该通道。

### 12.5 源码形态用户（git clone）

框架根无 `VERSION` 文件即判定为源码形态：「自动更新」页签显示「源码形态」标识与 git pull 指引，
不出现一键更新按钮。升级方式：

```bash
cd <框架根> && git pull && python3 install.sh   # 依赖变化时重跑安装（幂等）
```

### 12.6 回滚副本（`.old-<时间戳>`）手动恢复

每次成功换装保留**一代**回滚副本（框架根同级的 `fenix-harness.old-<时间戳>` 目录）。更新后
出现异常需要立即回退时：

```bash
# 1. 停服务（systemd 系统级承载实例；unit 名按 systemctl list-unit-files 'fenix-harness-*' 实查）
systemctl stop 'fenix-harness-*.service' fenix-dashboard.service
# 2. 换回旧版目录（当前框架根挪到一边，回滚副本改回原名，路径必须不变）
mv <框架根> <框架根>.update-failed-手工
mv <框架根同级的 fenix-harness.old-<时间戳>> <框架根>
# 3. 拉回服务
systemctl start 'fenix-harness-*.service' fenix-dashboard.service
```

详见帮助中心「自动更新排障 runbook」（runbooks/13-self-update.md）：status.json 字段
解读、常见失败原因（限流/私库无凭证/Windows 占用/在飞 run 拒绝）与更新中断后半换装态
的人工恢复步骤。
