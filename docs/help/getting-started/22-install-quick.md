# 快速安装

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本文给出 Fenix 的安装路径。推荐把安装交给 harness 自动完成，手动安装只作为自动安装不可用时的备选；末尾用 `/fenix-status` 验证。

## 自动安装（推荐）

在 Claude Code 或 dsh web 的对话框里发送下面这句话，agent 会按部署手册逐步完成下载、安装、项目骨架生成与 daemon 启动，并在每个阶段做验证。

```text
按照 https://dev.icyfenix.cn/install.md 指引安装 Fenix Harness Harness
```

部署手册面向代部署的 agent 编写，覆盖 Linux 与 Windows 上 Claude Code 与 dsh 各自的通道、支持矩阵与验证门。机器上同时有 Claude Code 与 dsh 或两者都不明确时，agent 会向你确认一次日常用哪个 harness。安装完成后直接跳到[验证门](#验证门)。

## 手动安装

自动安装不可用时按下文操作。先准备 Python 3.10+、Git 与 Node.js 24+，并安装 Claude Code CLI（`npm install -g @anthropic-ai/claude-code`）；pnpm 10+ 可用 `corepack enable && corepack prepare pnpm@latest --activate` 启用。准备并进入项目目录，下文以 `myproj` 为例。Linux 需要可用的 systemd user session；Windows 需要先用 `winget install -e --id NSSM.NSSM` 把 NSSM 装进 PATH。

### 1. 下载最新发布包

Linux 在终端依次执行下面的命令。第一行取最新版本号，第二行走镜像下载；镜像不可达时改用第三行直连。

```bash
V=$(curl -s https://api.github.com/repos/fenixsoft/fenix-harness/releases/latest \
  | grep -m1 '"tag_name"' | cut -d'"' -f4)

curl -fL -o "fenix-harness-${V}.tar.gz" \
  "https://ghfast.top/https://github.com/fenixsoft/fenix-harness/releases/download/${V}/fenix-harness-${V}.tar.gz"

# 镜像不可达时直连：
curl -fL -o "fenix-harness-${V}.tar.gz" \
  "https://github.com/fenixsoft/fenix-harness/releases/download/${V}/fenix-harness-${V}.tar.gz"
```

Windows 在同一 PowerShell 会话里依次执行下面的命令。镜像不可达时，把地址里的 `https://ghfast.top/` 去掉再重试。

```powershell
$V = (Invoke-RestMethod "https://api.github.com/repos/fenixsoft/fenix-harness/releases/latest").tag_name

curl.exe -L --fail -o "fenix-harness-$V.zip" `
  "https://ghfast.top/https://github.com/fenixsoft/fenix-harness/releases/download/$V/fenix-harness-$V.zip"
```

### 2. 解压并运行安装器

Linux 在终端执行：

```bash
mkdir -p ~/fenix-harness
tar -xzf "fenix-harness-${V}.tar.gz" -C ~/fenix-harness
cd ~/fenix-harness/fenix-harness-*
bash install.sh
```

Windows 在 PowerShell 里执行：

```powershell
Expand-Archive "fenix-harness-$V.zip" -DestinationPath "$env:USERPROFILE\fenix-harness"
Set-Location (Get-ChildItem "$env:USERPROFILE\fenix-harness" -Directory -Filter 'fenix-harness-*').FullName
powershell -ExecutionPolicy Bypass -File install.ps1
```

安装器会检查 Python、git 与 Claude Code CLI，把 `/fenix-*` 技能装进 `~/.claude/skills/`，并把 `fenix-init` 加进 PATH。如果提示 `fenix-init` 不在 PATH，按提示把对应目录加入 PATH 并重开终端。

### 3. 生成项目骨架

Linux 在终端执行：

```bash
cd ~/myproj
fenix-init . --name myproj --type web
```

Windows 在项目目录里执行同样的 `fenix-init` 命令。

### 4. 启动框架

在项目目录打开 Claude Code，在对话框里输入下面这条命令。`/fenix-*` 是 Claude Code 的斜杠命令，不是终端命令。

```text
/fenix-setup
```

它会补齐 `.fenix/` 配置并启动 daemon。dsh 通道、daemon 服务化（systemd 或 NSSM 承载）、代理与镜像等细节都在部署手册 `docs/install.md` 里，该手册面向代部署的 agent 与运维，不在帮助中心内。

## 验证门

在项目目录的 Claude Code 里输入下面这条命令。

```text
/fenix-status
```

看到 daemon 处于运行中并列出项目状态总览，就说明安装可用。接着可以走[首个 SPEC 教程](23-first-spec-tutorial.md)。
