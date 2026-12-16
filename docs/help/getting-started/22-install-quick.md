# 快速安装

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本文给出 Linux 与 Windows 上的最短安装路径，每步只保留必要命令，末尾用 `/fenix-status` 验证安装。dsh 通道、daemon 服务化细节与代理配置不在快速路径里，步骤 4 会指向完整部署手册。

## 前置条件

- 准备 Python 3.10+、Git 与 Node.js 24+，并安装 Claude Code CLI，命令是 `npm install -g @anthropic-ai/claude-code`；pnpm 10+ 可用 `corepack enable && corepack prepare pnpm@latest --activate` 启用。
- 准备并进入项目目录，下文以 `myproj` 为例。
- Linux 需要可用的 systemd user session；Windows 需要先用 `winget install -e --id NSSM.NSSM` 把 NSSM 装进 PATH。

## 安装步骤

### 1. 下载最新发布包

Linux 在终端执行下面这条命令。

```bash
V=$(curl -s https://api.github.com/repos/fenixsoft/fenixd/releases/latest | grep -m1 '"tag_name"' | cut -d'"' -f4) && curl -fL -o "fenixd-${V}.tar.gz" "https://ghfast.top/https://github.com/fenixsoft/fenixd/releases/download/${V}/fenixd-${V}.tar.gz" || curl -fL -o "fenixd-${V}.tar.gz" "https://github.com/fenixsoft/fenixd/releases/download/${V}/fenixd-${V}.tar.gz"
```

Windows 在同一 PowerShell 会话里继续执行下面这条命令。镜像不可达时，把地址里的 `https://ghfast.top/` 去掉再重试。

```powershell
$V = (Invoke-RestMethod "https://api.github.com/repos/fenixsoft/fenixd/releases/latest").tag_name; curl.exe -L --fail -o "fenixd-$V.zip" "https://ghfast.top/https://github.com/fenixsoft/fenixd/releases/download/$V/fenixd-$V.zip"
```

### 2. 解压并运行安装器

Linux 在终端执行下面这条命令。

```bash
mkdir -p ~/fenixd && tar -xzf "fenixd-${V}.tar.gz" -C ~/fenixd && (cd ~/fenixd/fenixd-* && bash install.sh)
```

Windows 在 PowerShell 里执行下面这条命令。

```powershell
Expand-Archive "fenixd-$V.zip" -DestinationPath "$env:USERPROFILE\fenixd"; Set-Location (Get-ChildItem "$env:USERPROFILE\fenixd" -Directory -Filter 'fenixd-*').FullName; powershell -ExecutionPolicy Bypass -File install.ps1
```

安装器会检查 Python、git 与 Claude Code CLI，把 `/fenix-*` 技能装进 `~/.claude/skills/`，并把 `fenix-init` 加进 PATH。如果提示 `fenix-init` 不在 PATH，按提示把对应目录加入 PATH 并重开终端。

### 3. 生成项目骨架

Linux 在终端执行下面这条命令。

```bash
cd ~/myproj && fenix-init . --name myproj --type web
```

Windows 在项目目录里执行下面这条命令。

```powershell
fenix-init . --name myproj --type web
```

### 4. 启动框架

在项目目录打开 Claude Code，在对话框里输入下面这条命令。`/fenix-*` 是 Claude Code 的斜杠命令，不是终端命令。

```text
/fenix-setup
```

它会补齐 `.fenix/` 配置并启动 daemon。若你还需要 dsh 通道、daemon 服务化（systemd 或 NSSM 承载）、代理与镜像或发布包校验细节，完整步骤在仓库根目录的部署手册 `docs/install.md`，该手册面向代部署的 agent 与运维，不在帮助中心内。

## 验证门

在项目目录的 Claude Code 里执行下面这条命令。

```text
/fenix-status
```

看到 daemon 处于运行中并列出项目状态总览，就说明安装可用。接着可以走[第一个真实 SPEC](23-first-spec-tutorial.md)。
