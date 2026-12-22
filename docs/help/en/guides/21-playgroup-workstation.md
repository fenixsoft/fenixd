# Test workstations

> Last updated: 2026-12-19 ｜ Applies to: ≥ v0.2.31

This page introduces the test workstation flavors playgroup provides, the command surface and live view of each flavor, how integration verification rounds choose and consume workstations, and how to install and register playgroup and reach the live view remotely.

playgroup is a test workstation project that is **optional and installed separately**, with fenixd-playgroup as its own repository. It unifies containerized workstations and physical-machine endpoints under one CLI surface, `python3 -m playgroup ...`, so that agents can run remote commands, and the Windows desktop workstation can also be driven through its desktop state. The Fenix framework **consumes it read-only with zero hard dependency**; on a machine without playgroup, the framework's core functionality is completely unaffected, the Dashboard shows no workstation observation entry, and the agent skill falls back to the baseline lane automatically.

```mermaid
flowchart LR
    A[agent / Dashboard] --> B{two-sided probe}
    B -- registry missing<br/>or describe fails --> F[not-installed semantics]
    F --> G[observation entry hidden<br/>agent falls back to the win-vm baseline lane]
    B -- both sides hit --> C[consume through the unified CLI<br/>exec / drive / adb / describe]
    C --> H[JSONL operation trace<br/>visible in the Dashboard timeline]
```

## Workstation flavors

playgroup tells workstations apart by flavor. In `describe --json`, each endpoint entry marks its flavor with the `flavor` field, and a missing field is treated as `windows`. The differences between the flavors are listed below.

| Flavor | System | Command channel | Live view | Typical use |
|---|---|---|---|---|
| `windows` (default) | Windows 11 desktop | SSH with PowerShell as the default shell, plus a structured desktop channel | Desktop live view | Desktop programs, and verifications that need to see the interface or click buttons |
| `windows-ssh` | Shares the same system disk as `windows` | SSH with PowerShell | Terminal live view | Pure command-line verification on Windows, such as CLI tools and server programs |
| `linux-ssh` | Debian on a slim base | SSH with bash | Terminal live view | Linux target programs, scripts, and build verification |
| `android` | Android 14 container | adb | Android screen | Automation such as installing APKs, injecting input, and dumping the view hierarchy |

`windows-ssh` and `windows` use the same system disk image, and the only difference is whether the picture and remote desktop ports are mapped, so the environment under test is identical for both. The images for `linux-ssh` and `android` are baked on the playgroup side, with slim base variants chosen to keep the size down. The adb port of an Android workstation binds only to the machine's loopback address and is never exposed to the LAN.

## Workstation detection

The framework uses a **two-sided probe** to decide whether playgroup is available, and only when both sides hit is it considered installed. The **manifest side** checks whether `~/.fenix-playgroup/registry.json` exists and parses; the **liveness side** runs `python3 -m playgroup describe --json` in the fenixd-playgroup repository directory and sees whether it returns `"installed": true` within a 5-second window.

When either side misses, whether the file is missing or corrupted, the subprocess times out, or it returns `installed: false`, it is treated as not installed across the board. The Dashboard then shows no workstation observation entry, with no error and no empty shell, and the agent skill **falls back to the baseline lane**. The probe result is cached for 60 seconds, so a refresh does not spawn a subprocess every time.

The describe output also tells which flavors are available. The `windows` flavor needs no capability key and is always available; the other capabilities follow the table below.

| `capabilities` key | Meaning when true |
|---|---|
| `windows_ssh` | A `windows-ssh` workstation can be created |
| `linux_ssh` | A `linux-ssh` workstation can be created |
| `android` | An `android` workstation can be created |
| `terminal` | The terminal live view is supported |

## How agents use workstations

After the framework is installed, the agent side has the `fenix-playgroup` skill under `skills/fenix-playgroup/`, distributed as a symlink by install.sh. It is a **probing, optional skill**: when it finds a workstation it operates through the unified CLI, and when it does not it silently falls back to the win-vm baseline lane and carries on with the task instead of failing with an error. The skill picks the command surface by the endpoint's `flavor`; the table below gives the commands available for each flavor with examples, and every command runs in the fenixd-playgroup repository directory.

| Command | Purpose | Available flavors | Example |
|---|---|---|---|
| `describe --json` | Probe: outputs the manifest, endpoint health, and capability keys | All | `python3 -m playgroup describe --json` |
| `exec <endpoint> -- <command>` (Windows) | SSH text channel, PowerShell, no screenshots | `windows`, `windows-ssh` | `python3 -m playgroup exec win11 -- hostname` |
| `exec <endpoint> -- <command>` (Linux) | SSH text channel, bash, working directory `/workspace`, python3 included | `linux-ssh` | `python3 -m playgroup exec lv-1 -- uname -s` |
| `exec <endpoint> -- <command>` (Android) | Runs through adb shell with the exit code passed through as is | `android` | `python3 -m playgroup exec an-1 -- getprop ro.build.version.release` |
| `adb <endpoint> -- <adb subcommand>` | Passes adb subcommands through as is, for example installing an APK, injecting input, or dumping the view hierarchy | `android` | `python3 -m playgroup adb an-1 -- install -r /tmp/app.apk` |
| `drive <endpoint> -- <tool> [k=v ...]` | MCP over SSH structured channel: reads desktop state, clicks, and the like | `windows` | `python3 -m playgroup drive win11 -- get_desktop_state` |
| `push <endpoint> --local <host file> --remote <path>` | File delivery with sha256 verification before it lands; scp on Windows and Linux, adb push on Android | All | `python3 -m playgroup push win11 --local ./repo.tar --remote C:/iv/repo.tar` |
| `kit install <endpoint> [--visible]` | Idempotent offline installation of the workstation's Python runtime; `--visible` runs the installation in a visible desktop window; `linux-ssh` includes python3 and takes the fast path | `windows`, `linux-ssh` | `python3 -m playgroup kit install win11 --visible` |
| `run-visible <endpoint> --script <host .ps1> [--keep]` | Runs a script in a visible desktop window on the workstation and returns output and exit code synchronously; `--keep` keeps the window until the workstation is destroyed | `windows` | `python3 -m playgroup run-visible win11 --script ./step.ps1 --keep` |

For a command a flavor does not support, the CLI rejects it with exit code 2 and states the reason, for example calling `drive` on an SSH workstation. The agent should switch to a command the flavor supports and state honestly in the verdict which scenarios could not be run.

`push` / `kit` / `run-visible` need a fairly recent fenixd-playgroup. On an older version where these commands do not exist, the agent's script switches to running them synchronously through `exec`, redirecting output to a file on the workstation and reading it back, and leaves a trace in the verdict note. `run-visible` exists because `exec` runs through the Windows OpenSSH service, where the processes it starts live in Session 0; the desktop embedded in the Dashboard belongs to an interactive session and cannot see those processes, and they are killed as soon as the SSH session ends.

The skill and the agent both follow the discipline below.

- **drive takes no screenshots by default**, with the `--text-only` semantics built in as the default: it produces accessibility-tree text and captures no visual frames; add `--allow-visual` explicitly only when visual output is truly needed, and that call is logged.
- **`--dump-dir` leaves a trace**: diagnostic calls add `--dump-dir <directory>` explicitly, writing the raw MCP request and response, and the accessibility-tree text, to disk per call for later review.
- Read-only first: observation operations such as describe, get_desktop_state, and read-only text commands take precedence over change operations.
- Every operation is traced automatically in `~/.fenix-playgroup/logs/<endpoint>.jsonl`, which is what the Dashboard's operation log area reads, so in the GUI you can see what the agent did to the workstation.

## Choosing a workstation flavor

Integration verification rounds create containers by flavor. The round flavor is chosen with the following precedence: an explicit `flavor` carried by the trigger request beats the `iv.flavor` setting, which beats `windows`. On a manual trigger, both the confirmation layer of "Start integration verification" on the detail page and "Start again" in the round dialog offer a "Workstation flavor" choice that lists only the flavors currently available; when `windows` is the only available flavor, no selector is shown.

The configuration key is written in the project-level `.fenix/config.yaml`, and automatic extra rounds take only this configured value.

```yaml
iv:
  flavor: linux-ssh   # windows (default) / windows-ssh / linux-ssh / android
```

What happens with a flavor that is not ready depends on how the round was triggered. An automatic round configured with a flavor that is not ready is recorded as an infra failure with the reason workstation flavor not ready, with no container created and no retry; on a manual trigger the frontend shows "Workstation flavor not ready" and starts no round. The system does not infer the platform to test from the SPEC's content, so for a SPEC that needs a Linux or Android workstation, pick the flavor when triggering or configure a default flavor for the project.

The differences between the flavors in ports, startup time, and where the system disk comes from are listed below.

| Flavor | Host ports allocated | Startup to ready | System disk |
|---|---|---|---|
| `windows` | SSH, picture, remote desktop | About 20 seconds | Read-only gold disk plus a per-round temporary write layer |
| `windows-ssh` | SSH | About 20 seconds | The same gold disk as `windows` |
| `linux-ssh` | SSH | A few seconds | Included in the image |
| `android` | adb, picture | About 40 to 90 seconds | Included in the image, data discarded with the container |

## Observing workstations in the Dashboard

The entry point for watching a workstation is on the SPEC detail page. The integration verification node on the run timeline shows the round number, status, and workstation flavor; opening the node enters the round dialog, which contains the live view tab, the scenario list, and the operation log area. The live view tab shows a different picture by flavor, and every picture is observation only: the observer's keyboard and mouse never reach the workstation under test.

| Flavor | Live view tab | Content |
|---|---|---|
| `windows` | Desktop live view | The workstation desktop, noVNC embedded through the same-origin reverse proxy |
| `android` | Android screen | The device screen, noVNC embedded through the same-origin reverse proxy |
| `windows-ssh`, `linux-ssh` | Terminal live view | The commands the agent ran through `exec` and their output, replayed live in terminal style, with error output in red |

The live views of the flavors follow: the VNC pictures of the Windows desktop workstation and the Android workstation, then the read-only terminals of the `windows-ssh` and `linux-ssh` workstations. In the terminals each command header carries a timestamp, and the error output of a failed command is shown in red.

![Desktop live view of the windows flavor: a PowerShell window started by run-visible on the Windows 11 desktop, printing the host name, OS version, user, and shell version, with the window kept for the life of the workstation](../../images/21-live-windows-desktop.png)

![Android screen of the android flavor: the English Settings app open on the device screen, listing entries such as Network, Connected devices, Apps, and Notifications](../../images/21-live-android.png)

![Terminal live view of the windows-ssh flavor: timestamped PowerShell commands and output, including the OS version table, a process table, and the C drive usage table, with the error output of the last command in red](../../images/21-live-terminal-windows-ssh.png)

![Terminal live view of the linux-ssh flavor: timestamped bash commands and output, including the distribution name, kernel version, Python and git versions, and a working directory listing, with the error output of the last command in red](../../images/21-live-terminal-linux-ssh.png)

The terminal live view is served by a read-only terminal service on the playgroup side. When a workstation has no picture to watch, the observer sees the stream of commands the agent actually ran, which is a different way of watching from looking at the screen of a desktop workstation. The dialog also has a "Pop out live window" button for watching in a separate window. See the [Dashboard handbook](08-dashboard.md).

The read-only endpoints behind these views include the same-origin viewer reverse proxy `/api/playgroup/viewer/<endpoint>/`, which only forwards addresses registered in the registry; `/api/playgroup/summary`, whose endpoint whitelist includes `flavor`, `viewer_kind`, and `terminal_available`; and `/api/playgroup/logs/<endpoint>`, which serves the log tail.

On a machine without playgroup, the integration verification entry only shows a not-installed notice, starts no round, and never produces a 5xx. No failure on the workstation side affects the rest of the page.

## Container semantics for integration verification

An integration verification round is Fenix Harness's **lifecycle-style consumption** of a workstation, unlike the one-off exec consumption of the agent sessions described above. Each integration verification round has exclusive use of its own container workstation, with an expected endpoint name of the form `iv-<spec>-<round>`; while the CLI does not yet support custom ids, the round ↔ actual endpoint mapping in the round ledger is authoritative. Integration verification rounds of several SPECs run in parallel, and containers are never shared.

A round workstation is destroyed after use. The Windows flavors start from a read-only gold disk, each round writes only its own temporary write layer, and the system disk itself stays read-only; the Linux and Android flavors start straight from their images. Before a flavor is used for the first time, the gold disk or image has to be prepared on the playgroup side. After a round reaches a terminal state, whether passed, failed, or stopped, the system runs `playgroup destroy` on that round's container and confirms the registry endpoint is removed. The sweep after a daemon crash and restart marks for destruction any orphaned endpoint in the registry with the `iv-` prefix that has no active round behind it.

The number of rounds running at once is capped by the `iv.max_parallel` setting, default 2; rounds beyond the cap queue up, which keeps stacked container memory from running away. Starting a round on a machine without playgroup records an infra failure immediately with the reason workstation not installed, creates no container, and neither retries nor alerts; the fenix core and the other lanes notice nothing, and the test suite stays green on machines without playgroup.

## Installation and registration

fenixd-playgroup is a separate project, and its installation steps are in its own documentation. Each flavor also has its own one-time preparation: the Linux and Android workstations need their images baked first, and the Android workstation also requires the host to load the binder kernel module; the exact commands are in docs/help/manual-steps.md in the fenixd-playgroup repository. Once it is installed, the only thing left on this framework's side is to register the agent skill symlink, as follows.

```bash
# Option 1 (recommended): rerun the framework's install.sh; all skills under skills/ get symlinked together
./install.sh

# Option 2: register a single symlink by hand
ln -sfn /root/fenix-harness/skills/fenix-playgroup ~/.claude/skills/fenix-playgroup
readlink ~/.claude/skills/fenix-playgroup   # verify the link points where it should
```

After registration, newly opened agent sessions can load the fenix-playgroup skill. If the symlink already exists but points somewhere wrong, the `ln -sfn` above repoints it atomically, and the operation is idempotent.

The workstation observation entry on the Dashboard side takes effect only after the dashboard process restarts; the new routes and frontend artifacts load with the restart.

## Remote access to the live view

The picture ports and the read-only terminal service port all bind to `127.0.0.1`, reachable directly from a browser on the same machine. When a remote user reaches the Dashboard on port 8787 through an frp tunnel, the live view goes through the **same-origin reverse proxy**, so you do not need a separate tunnel for these ports. Only when WebSocket passthrough of the reverse proxy is blocked under a particular deployment, which shows up as a black live view and a WebSocket connection failure in the browser console, is the fallback to add frp passthrough for the picture port, for example forwarding 8007 to the machine's 8007; the live view then connects directly to the picture port, and the rest of the Dashboard is unaffected.

## Credentials and security discipline

- Workstation credentials, such as the SSH password, exist only in fenixd-playgroup's gitignored `.env` file with 0600 permissions, read by its own CLI; the framework side neither stores nor passes through any credentials. The Android workstation has no login credentials, and its adb port binds only to the machine's loopback address.
- The Dashboard's workstation API is a **read-only whitelisted payload**; an endpoint's SSH address, adb address, username, and credential references never appear in any API response.
- The transcript behind the terminal live view stores only commands and output, with credentials redacted before writing; the observation page is always read-only.
- For the general discipline on sensitive data at rest, see [Security and privacy](17-safety-privacy.md).

## Related documents

- [Dashboard handbook](08-dashboard.md) — the workstation observation entry and the round dialog
- [CLI handbook](../reference/04-cli.md) — detailed use of the framework's own /fenix-* skills
- [API reference](../reference/18-api-reference.md) — the integration verification endpoints and the `flavor` parameter
- [Security and privacy](17-safety-privacy.md) — the framework-level discipline on credentials and data at rest
- [Help center home](../README.md) — back to this help center
