# Windows test workstations

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page introduces how playgroup workstations are detected, how agents and the Dashboard use them, the container semantics of integration verification rounds, and how to install and register playgroup and reach the live view remotely.

playgroup is a Windows test workstation project that is **optional and installed separately**, with fenixd-playgroup as its own repository. It unifies containerized workstations and physical-machine endpoints under one CLI surface, `python3 -m playgroup ...`, so that agents can run remote commands and drive desktop state. The Fenix framework **consumes it read-only with zero hard dependency**; on a machine without playgroup, the framework's core functionality is completely unaffected, the Dashboard shows no workstation panel, and the agent skill falls back to the baseline lane automatically.

```mermaid
flowchart LR
    A[agent / Dashboard] --> B{two-sided probe}
    B -- registry missing<br/>or describe fails --> F[not-installed semantics]
    F --> G[panel hidden entirely<br/>agent falls back to the win-vm baseline lane]
    B -- both sides hit --> C[consume through the unified CLI<br/>exec / drive / describe]
    C --> H[JSONL operation trace<br/>visible in the panel timeline]
```

## Workstation detection

The framework uses a **two-sided probe** to decide whether playgroup is available, and only when both sides hit is it considered installed. The **manifest side** checks whether `~/.fenix-playgroup/registry.json` exists and parses; the **liveness side** runs `python3 -m playgroup describe --json` in the fenixd-playgroup repository directory and sees whether it returns `"installed": true` within a 5-second window.

When either side misses, whether the file is missing or corrupted, the subprocess times out, or it returns `installed: false`, it is treated as not installed across the board. The Dashboard's workstation panel is then **hidden entirely**, with no error and no empty shell, and the agent skill **falls back to the baseline lane**. The probe result is cached for 60 seconds, so a refresh does not spawn a subprocess every time.

## How agents use workstations

After the framework is installed, the agent side has the `fenix-playgroup` skill under `skills/fenix-playgroup/`, distributed as a symlink by install.sh. It is a **probing, optional skill**: when it finds a workstation it operates through the unified CLI, and when it does not it silently falls back to the win-vm baseline lane and carries on with the task instead of failing with an error.

The unified CLI interface is as follows; every command runs in the fenixd-playgroup repository directory.

| Command | Purpose | Example |
|------|------|------|
| `describe --json` | Probe: manifest + endpoint health and liveness | `python3 -m playgroup describe --json` |
| `exec <endpoint> -- <command>` | SSH/PowerShell text channel (no screenshots) | `python3 -m playgroup exec win11 -- hostname` |
| `drive <endpoint> -- <tool> [k=v ...]` | MCP over SSH structured channel (desktop state, clicks, and the like) | `python3 -m playgroup drive win11 -- get_desktop_state` |
| `push <endpoint> --local <host file> --remote <path>` | File delivery (SFTP + sha256 verification) | `python3 -m playgroup push win11 --local ./repo.tar --remote C:/iv/repo.tar` |
| `kit install <endpoint> [--visible]` | Idempotent offline installation of the workstation's Python runtime (Python embeddable + pytest and the like); `--visible` runs the installation in a visible desktop window | `python3 -m playgroup kit install win11 --visible` (afterwards use `C:/playgroup/py/python.exe`) |
| `run-visible <endpoint> --script <host .ps1> [--keep]` | Runs a script in a visible desktop window on the workstation and returns output and exit code synchronously; `--keep` keeps the window until the workstation is destroyed (one-off workstation) | `python3 -m playgroup run-visible win11 --script ./step.ps1 --keep` |

`push` / `kit` / `run-visible` need a fairly recent fenixd-playgroup. On an older version where these commands do not exist, the agent's script switches to running them synchronously through `exec`, redirecting output to a file on the workstation and reading it back; delivery and runtime fall back to the minimal substitute path and leave a trace in the verdict note. `run-visible` exists because `exec` runs through the Windows OpenSSH service, where the processes it starts live in Session 0; the VNC desktop embedded in the Dashboard belongs to an interactive session and cannot see those processes, and they are killed as soon as the SSH session ends.

The skill and the agent both follow the discipline below.

- **drive takes no screenshots by default**, with the `--text-only` semantics built in as the default: it produces accessibility-tree text and captures no visual frames; add `--allow-visual` explicitly only when visual output is truly needed, and that call is logged.
- **`--dump-dir` leaves a trace**: diagnostic calls add `--dump-dir <directory>` explicitly, writing the raw MCP request/response and the accessibility-tree text to disk per call for later review.
- **Read-only first**: observation operations such as describe / get_desktop_state / read-only text commands take precedence over change operations.
- Every operation is traced automatically in `~/.fenix-playgroup/logs/<endpoint>.jsonl`, which is what the Dashboard panel's timeline reads, so in the GUI you can see what the agent did to the workstation.

## Workstation flavors

The workstation flavors fenixd-playgroup can provide are listed below. In `describe --json`, each endpoint entry marks its flavor with the `flavor` field, and a missing field is treated as `windows`; the top-level `capabilities` reports the `windows_ssh` / `linux_ssh` / `android` / `terminal` capability keys. **Pick the command surface by `flavor` first, and do not blindly try unsupported commands**:

| flavor | Command surface | Boundaries and substitute paths |
| --- | --- | --- |
| `windows` | `exec` (PowerShell) / `drive` / `push` / `kit` / `run-visible` | None |
| `windows-ssh` | `exec` (PowerShell) / `push` | No desktop: `drive` / `run-visible` are unavailable; desktop-type scenarios use `exec` for the parts that can be expressed as commands, and anything that cannot be run gets an honest verdict |
| `linux-ssh` | `exec` (bash, working directory `/workspace`, python3 included) / `push` / `kit` (fast path) | No desktop: `drive` / `run-visible` are unavailable |
| `android` | `exec` (through adb shell) / `playgroup adb <endpoint> -- <subcommand>` / `push` | No `drive` / `run-visible` / `kit`: installing APKs, `input`, `uiautomator`, and the like all pass through `playgroup adb` |

Integration verification rounds create containers by flavor. The `windows` flavor allocates SSH / viewer / RDP ports, `windows-ssh` and `linux-ssh` allocate only an SSH port, and `android` allocates adb and viewer ports. Flavor availability is gated by `capabilities`; an older playgroup that does not report the newer capability keys is equivalent to only `windows` being available.

The round flavor is chosen with the following precedence: an explicit `flavor` carried by the trigger request, that is, the value selected in the detail page or round dialog selector, beats the `iv.flavor` setting, which beats `windows`. An example of the configuration key, written in the project-level `.fenix/config.yaml`:

```yaml
iv:
  flavor: linux-ssh   # windows (default) / windows-ssh / linux-ssh / android
```

Automatic extra rounds take only the configured value; when the configured flavor is not ready, the round is recorded as an infra failure with the reason workstation flavor not ready, with no container created and no retry. A manual trigger with an invalid flavor returns 400; when the flavor is valid but not ready, the frontend shows "Workstation flavor not ready" and starts no round.

## Observing workstations in the Dashboard

The entry point for watching a workstation is on the SPEC detail page. The integration verification node on the run timeline and the round dialog carry the node shape and the pop-out live view, and display the scenario list and the JSONL log tail; the live view comes as a desktop, an Android screen, or a read-only terminal depending on flavor. See the [Dashboard handbook](08-dashboard.md). The read-only endpoints behind these views include the same-origin viewer reverse proxy `/api/playgroup/viewer/<endpoint>/`, which only forwards addresses registered in the registry; `/api/playgroup/summary`, whose endpoint whitelist includes `flavor` / `viewer_kind` / `terminal_available`; and `/api/playgroup/logs/<endpoint>`, which serves the log tail.

On a machine without playgroup, the integration verification entry only shows a not-installed notice, starts no round, and never produces a 5xx. No failure on the workstation side affects the rest of the page.

## Container semantics for integration verification

An integration verification round is fenixd's **lifecycle-style consumption** of a workstation, unlike the one-off exec/drive consumption of the agent sessions described above. Each integration verification round has exclusive use of its own container workstation, with an expected endpoint name of the form `iv-<spec>-<round>`; while the CLI does not yet support custom ids, the round ↔ actual endpoint mapping in the round ledger is authoritative. Integration verification rounds of several SPECs run in parallel, and containers are never shared.

The image's `VOLUME /storage` gives each round's container a fresh anonymous volume, and copying the content takes seconds; the real slow point is unpacking the roughly 30GB of image layers the first time a cold machine runs create, which can take up to 30 minutes with no progress events, see item 3 of Image deployment across machines in the README. Once unpacking is done, create takes seconds. Do not destroy the container while unpacking is in progress, or the cache stays incomplete and every round cold-starts; orphaned anonymous volumes can be reclaimed with `docker volume prune`.

After a round reaches a terminal state, whether passed, failed, or stopped, the system runs `playgroup destroy` on that round's container and confirms the registry endpoint is removed. The sweep after a daemon crash and restart marks for destruction any orphaned endpoint in the registry with the `iv-` prefix that has no active round behind it.

The number of rounds running at once is capped by the `iv.max_parallel` setting, default 2; rounds beyond the cap queue up, which keeps stacked container memory from running away. Starting a round on a machine without playgroup records an infra failure immediately with the reason workstation not installed, creates no container, and neither retries nor alerts; the fenix core and the other lanes notice nothing, and the test suite stays green on machines without playgroup.

## Installation and registration

fenixd-playgroup is a separate project, and its installation steps are in its own documentation. Once it is installed, the only thing left on this framework's side is to register the agent skill symlink, as follows.

```bash
# Option 1 (recommended): rerun the framework's install.sh; all skills under skills/ get symlinked together
./install.sh

# Option 2: register a single symlink by hand
ln -sfn /root/fenixd/skills/fenix-playgroup ~/.claude/skills/fenix-playgroup
readlink ~/.claude/skills/fenix-playgroup   # verify the link points where it should
```

After registration, newly opened agent sessions can load the fenix-playgroup skill. If the symlink already exists but points somewhere wrong, the `ln -sfn` above repoints it atomically, and the operation is idempotent.

The Dashboard panel takes effect only after the dashboard process restarts; the new routes and frontend artifacts load with the restart.

## Remote access to the live view

The viewer port binds to `127.0.0.1` on the 8006/8007/8009 port range, reachable directly from a browser on the same machine. When a remote user reaches the Dashboard on port 8787 through an frp tunnel, the live picture goes through the **same-origin reverse proxy**, so you do not need a separate tunnel for the viewer port. Only when WebSocket passthrough of the reverse proxy is blocked under a particular deployment, which shows up as a black live view in the panel and a WebSocket connection failure in the browser console, is the fallback to add frp passthrough for the viewer port, for example forwarding 8007 to the machine's 8007; the live view then connects directly to the viewer port, and the rest of the panel is unaffected.

## Credentials and security discipline

- Workstation credentials, such as the SSH password, exist only in fenixd-playgroup's gitignored `.env` file with 0600 permissions, read by its own CLI; the framework side neither stores nor passes through any credentials.
- The Dashboard's workstation API is a **read-only whitelisted payload**; an endpoint's SSH address, username, and credential references never appear in any API response.
- For the general discipline on sensitive data at rest, see [Security and privacy](17-safety-privacy.md).

## Related documents

- [Dashboard handbook](08-dashboard.md) — the Overview page and the overall panel layout
- [CLI handbook](../reference/04-cli.md) — detailed use of the framework's own /fenix-* skills
- [Security and privacy](17-safety-privacy.md) — the framework-level discipline on credentials and data at rest
- [Help center home](../README.md) — back to this help center
