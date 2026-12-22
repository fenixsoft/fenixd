# Quick install

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page gives the installation paths for Fenix. The recommended path is to let the harness do the installation automatically; manual installation is the alternative when the automatic one is unavailable. Verify at the end with `/fenix-status`.

## Automatic install (recommended)

Send the sentence below in the Claude Code or dsh web prompt box. The agent follows the deployment manual step by step through the download, installation, project skeleton generation, and daemon start, validating at each stage.

```text
Install Fenix Harness Harness following the instructions at https://dev.icyfenix.cn/install.md
```

The deployment manual is written for the agent doing the deployment on your behalf. It covers the Claude Code and dsh channels on Linux and Windows, the support matrix, and the verification gate. When the machine has both Claude Code and dsh, or neither is clear, the agent asks you once which harness you use day to day. When the installation is done, jump straight to the [Verification gate](#verification-gate).

## Manual install

When the automatic install is unavailable, follow the steps below. First prepare Python 3.10+, Git, and Node.js 24+, and install the Claude Code CLI (`npm install -g @anthropic-ai/claude-code`); pnpm 10+ can be enabled with `corepack enable && corepack prepare pnpm@latest --activate`. Prepare the project directory and enter it; `myproj` is used below as the example. Linux requires a working systemd user session; on Windows, first put NSSM in PATH with `winget install -e --id NSSM.NSSM`.

### 1. Download the latest release

On Linux, run the following commands in a terminal in turn. The first line gets the latest version number and the second line downloads through the mirror; if the mirror is unreachable, use the direct connection in the third line instead.

```bash
V=$(curl -s https://api.github.com/repos/fenixsoft/fenix-harness/releases/latest \
  | grep -m1 '"tag_name"' | cut -d'"' -f4)

curl -fL -o "fenix-harness-${V}.tar.gz" \
  "https://ghfast.top/https://github.com/fenixsoft/fenix-harness/releases/download/${V}/fenix-harness-${V}.tar.gz"

# Direct connection when the mirror is unreachable:
curl -fL -o "fenix-harness-${V}.tar.gz" \
  "https://github.com/fenixsoft/fenix-harness/releases/download/${V}/fenix-harness-${V}.tar.gz"
```

On Windows, run the following commands in the same PowerShell session in turn. If the mirror is unreachable, remove `https://ghfast.top/` from the address and try again.

```powershell
$V = (Invoke-RestMethod "https://api.github.com/repos/fenixsoft/fenix-harness/releases/latest").tag_name

curl.exe -L --fail -o "fenix-harness-$V.zip" `
  "https://ghfast.top/https://github.com/fenixsoft/fenix-harness/releases/download/$V/fenix-harness-$V.zip"
```

### 2. Extract and run the installer

On Linux, run in a terminal:

```bash
mkdir -p ~/fenix-harness
tar -xzf "fenix-harness-${V}.tar.gz" -C ~/fenix-harness
cd ~/fenix-harness/fenix-harness-*
bash install.sh
```

On Windows, run in PowerShell:

```powershell
Expand-Archive "fenix-harness-$V.zip" -DestinationPath "$env:USERPROFILE\fenix-harness"
Set-Location (Get-ChildItem "$env:USERPROFILE\fenix-harness" -Directory -Filter 'fenix-harness-*').FullName
powershell -ExecutionPolicy Bypass -File install.ps1
```

The installer checks Python, git, and the Claude Code CLI, installs the `/fenix-*` skills into `~/.claude/skills/`, and adds `fenix-init` to PATH. If it reports that `fenix-init` is not in PATH, add the directory it names to PATH as prompted and reopen the terminal.

### 3. Generate the project skeleton

On Linux, run in a terminal:

```bash
cd ~/myproj
fenix-init . --name myproj --type web
```

On Windows, run the same `fenix-init` command in the project directory.

### 4. Start the framework

Open Claude Code in the project directory and type the following command in the prompt box. `/fenix-*` are Claude Code slash commands, not terminal commands.

```text
/fenix-setup
```

It completes the `.fenix/` configuration and starts the daemon. The dsh channel, running the daemon as a service (systemd or NSSM), proxies and mirrors, and other details are all in the deployment manual `docs/install.md`, which is written for the agent doing the deployment on your behalf and for operators, and is not part of the help center.

## Verification gate

In Claude Code in the project directory, type the following command.

```text
/fenix-status
```

When you see the daemon running and a status summary of the project, the installation works. Next you can go through the [First SPEC tutorial](23-first-spec-tutorial.md).
