# Auto-update troubleshooting

> Last updated: 2026-12-21 ｜ Applies to: ≥ v0.2.31

This page explains how to read the auto-update state fields, how to handle the common failure causes, how to set up credentials for a private repository in advance, and how to recover manually when an interrupted update has left the framework in a half-applied update state. For how the mechanism works and the CLI usage see [Upgrade and migration](19-upgrade-migration.md) (for the help center's master index see [Help index](../README.md)); for the configuration keys see the `update` section of the [configuration reference](../reference/09-config.md).

## Where state and audit files live

Everything here is framework-level and shared across projects (`~/.fenix/` does not migrate when the framework directory is swapped):

| File | Contents |
|------|------|
| `~/.fenix/update/status.json` | The single source of update state: local and remote versions of the framework/plugins, check time, failure reason, and apply orchestration phase |
| `~/.fenix/update/audits.jsonl` | Audit trail: one line per check/apply (trigger source, target version, stage sequence, result and reason, elapsed time) |
| `~/.fenix/update/check.lock` / `apply.lock` | Mutual-exclusion placeholder locks for check and apply (stale locks are swept automatically: check after 15 minutes, apply after 2 hours) |
| `<parent-of-framework-root>/fenix-harness.old-<timestamp>` | Rollback copy from the swap (only one generation is kept) |
| `<parent-of-framework-root>/fenix-harness-update-staging-<timestamp>` | Swap staging (cleaned up automatically on success/failure; for leftovers see the idempotent recovery below) |

Quick reference for the `status.json` fields (`bin/fenix_update.py status --json` prints them directly):

| Field | Meaning |
|------|------|
| `framework` / `plugins` | Each carries `local_version` (local), `remote_version` (remote latest), `form` (`artifact` = artifact form / `source` = source form / `unknown`), and `update_available` (the update-available decision; numeric semantic comparison, `v0.1.10 > v0.1.7`) |
| `last_check_at` / `last_success_at` | Time of the most recent attempt / of the most recent fully successful check (UTC) |
| `last_error` | Most recent failure reason (null on success) |
| `failure_count` / `next_check_after` | Consecutive failure count and the time the backoff expires (**manual checks are not restricted during the backoff window**; only the daemon's periodic check is postponed) |
| `apply` | The apply orchestration section, containing `phase` (`queued` accepted / `running` in progress / `success` / `failed`), `stages` (stage sequence: download→verify→staging→stop→swap→start→cleanup), `failed_stage` + `error` (failure location), and `rollback` (whether a rollback has happened) |

## Common failure causes and dispositions

### Check failure: GitHub API rate limit (403)

`last_error` reads like "GitHub API rate limited or refused (anonymous limit 60/h)". The anonymous quota is 60 requests per hour; the periodic check (24h) plus manual checks stay far below it, so repeated hits usually mean a script polling at high frequency or an egress IP sharing the quota with others.

**Disposition**: wait for the next hour window (the quota refreshes on the hour); or configure `update.mirror` to use a mirror (this only replaces the artifact download prefix, API domains do not go through the mirror; rate limiting belongs to the API side, so a mirror does not relieve check rate limits). A check failure does not affect any behavior of the installed framework.

### Check failure: no credentials for a private repository (401/404)

Fenix Harness is queried anonymously as a public repository; dsh-plugins tries anonymously first and falls back to local credentials on 401/404. When both legs fail, `last_error` reads like "credentials required (private repository and neither authentication leg obtained a usable token)".

**Setting up private repository credentials in advance** (pick one; they are used read-only and the engine never writes the token to disk):

```bash
# Leg 1: gh CLI login state
gh auth login            # or gh auth token, as long as it prints a non-empty token
# Leg 2: git credential helper (store form example)
git config --global credential.helper store
git credential approve <<'EOT'
protocol=https
host=github.com
username=<your-user>
password=<your-token>
EOT
```

Note: configuring `update.mirror` does **not** change the API query domain (it still queries api.github.com); private repository checks require credentials, and the mirror only speeds up artifact downloads.

### Apply failure: in-flight run refusal (preflight)

`apply.phase=failed`, `failed_stage=preflight`, and the error contains "in-flight runs exist". Before the swap, the preflight checks the non-archived records in each project's `.fenix/runs/*.jsonl` (anything written within 6 hours counts as in-flight) to protect in-flight runs from being interrupted by the shutdown.

**Disposition**: wait for the in-flight runs to finish and retry the one-click update. Records that never clear (left behind by a daemon crash) stop counting as in-flight after 6 hours; once you confirm no run is going you can retry directly.

### Apply failure: Windows directory in use (stop/swap stage)

`failed_stage=stop` or `swap`, and the error contains "occupancy not drained". A running process holding the framework directory as its CWD or through file handles makes the rename fail deterministically.

**Disposition**: confirm that every service process has been stopped (`sc query` for each NSSM service state); manually close the terminals/editors holding the framework directory and retry. On failure the local installation is untouched (stop failure) or has been rolled back automatically (swap failure), so no half-new, half-old mixed state is left behind.

### Apply failure: sha256 check / integrity assertion (verify / staging stage)

The downloaded artifact fails the checksum or staging is missing files (the manifest is aligned word for word with package.sh). The local installation is **untouched**; just retry. Repeated failures usually mean the mirror is lagging behind (when `update.mirror` is configured, the mirror-side artifact has not caught up with the Release); you can temporarily clear `update.mirror` to download directly.

### Apply failure: download stage (stalled read / connection reset)

The artifact download is retried automatically 2 times (3 attempts in total, each over a fresh connection, 2s/5s apart) and only reports a `download` stage failure if all of them fail; the local installation is untouched. If it still fails: retry directly (the failure is usually a long-lived connection stalling midway, and a new connection often goes through); or configure `update.mirror` in `~/.fenix/config.yaml` to use a mirror; if you run a local HTTP proxy (Clash, v2rayN, etc.) configure `update.proxy` to go through it (see "Configuring update.proxy to use a local proxy" below); the `HTTPS_PROXY`/`HTTP_PROXY` environment variables apply to the download (when `update.proxy` is not configured).

### Apply failure: orchestration process exits instantly when triggered from the CLI (Windows)

When you trigger an update from the CLI on Windows (`python3 bin/fenix_update.py apply …`) and the orchestration process vanishes right after spawn with no log at all, while the state file occasionally shows a leftover `already running`/`running`, it means the Job object took the **orchestration process itself** down when the triggering side exited (the supervision semantics accidentally hit a one-shot trigger form). The current version hands the Job handle over to the orchestration process to hold on its own at spawn time (`keep_job_after_parent`), so the trigger side exiting no longer drags it along; if you see this symptom, upgrade, or use "one-click update" on the dashboard settings page instead (web-triggered; the long-lived dashboard service does not trigger the linkage).

**Self-healing for a stuck running**: a hard kill of the orchestration process (power loss, kill -9, and the like) leaves the apply section of `status.json` stuck in `running` forever, and without an exemption it would refuse re-triggering forever. running and queued share the same orphan exemption: when the newer of `started_at` and `stages[-1].ts` is more than 2 hours old (the same source as the orchestration lock's stale grace period), the entry is treated as an orphan and re-triggering "one-click update" takes over directly; the status API exposes an `apply_stale` flag in sync, and the UI shows "possible abnormal interruption, you can re-trigger" on the in-progress card.

Quick reference for troubleshooting CLI triggers on Windows:

| What you see | What it means | Disposition |
|------|------|------|
| After a CLI trigger the orchestration process vanishes immediately with zero log | Job linkage accidentally killed the orchestration process (≤v0.2.2) | Upgrade to ≥v0.2.3; on old versions use the dashboard web trigger instead |
| `status.json` stuck at `running` / reports `already running` but there is no orchestration process | The previous orchestration process was hard-killed and the state never wrapped up | Since v0.2.4 an exemption applies automatically after the 2-hour grace period (just re-trigger "one-click update" to take over); on old versions edit `~/.fenix/update/status.json` by hand, delete the `"apply"` section, and restart the dashboard |
| On Windows the orchestration fails immediately at `swap` (`failed_stage: swap`); the service is stopped but the directory has not moved | The orchestration process's own CWD occupies the old framework root, and Windows forbids renaming the CWD directory of a live process (≤v0.2.6) | Upgrade to ≥v0.2.7 (the orchestration cwd moves to the framework root's parent directory); on old versions swap by hand: download the new artifact, unpack it, replace the framework root directory as a whole (service pointers stay unchanged), then start the service |
| The swap succeeded but the new skill / command does not show up | The skill registration step does not run automatically with an artifact update | Re-run the installer (idempotent; it only fills in registrations and does not touch data) and it takes effect |

### Mirror health probe (check stage alert)

When `update.mirror` is configured, every check (manual or periodic) sends a 1-byte Range probe to the mirror-form artifact URL (10s timeout): a failed probe **does not block the check** and does not change the update-available decision; it only records `mirror_warning` in the state (visible via `python3 bin/fenix_update.py status` or the dashboard update page API) with the message "the mirror source may be down or the path unavailable". In that case the apply will most likely fall back to the direct connection automatically after the mirror channel fails; the alert merely exposes the failure surface earlier, at the check stage. When the mirror is empty (official direct connection) no probe is sent and any leftover alert is cleared automatically.

### Configuring update.mirror to use a mainland China mirror (measured results)

**Simplest path: dashboard Settings → Auto-update → "Download source"**. Picking among Official site / Mirror acceleration (ghfast.top) / Backup mirror (ghproxy.net) writes this configuration for you (it takes effect on the next "one-click update" immediately, no restart needed); for a non-https mirror domain or a custom value with a suffix, choose "Custom" and enter it. The rest of this section describes configuring the same key by hand.

**The default is the mirror**: when the `update.mirror` key is missing, the download channel goes through the mirror by default (with automatic fallback to the official direct connection if the mirror fails); choosing "GitHub official" explicitly persists `mirror: ""` (an empty-string key = official direct connection, distinguishable from a missing key). Downloads run through two candidate channels: the configured mirror first, direct connection as the fallback, each channel getting 3 connection retries of its own, plus a 600s wall-clock hard cap and a Content-Length size assertion (a clean truncation retries immediately without waiting for sha256).

A gh-proxy-style mirror expects "the full original URL to follow the domain", so a `update.mirror` value **with the `/https://github.com` suffix** is compatible (mirror only does prefix substitution and the suffix is kept as is):

```yaml
update:
  mirror: https://ghfast.top/https://github.com
```

Measured results (13.5MB artifact fenix-harness-v0.2.1.tar.gz, home broadband direct connection):

| Mirror | Configuration value | Result |
|----|----|----|
| ghfast.top | `https://ghfast.top/https://github.com` | **Download completed in 15.4s (about 0.9MB/s), sha256 check passed** (recommended) |
| ghproxy.net | `https://ghproxy.net/https://github.com` | 7.4s for a small file, normal; 180s for a large file got only 5.3MB (about 30KB/s), backup only |
| ghproxy.homeboyc.cn / github.akams.cn / gh.llkk.cc / kkgithub.com / bgithub.xyz | — | 403 / 404 / timeout, unusable |

Keep a few mirror boundaries in mind. It only speeds up artifact downloads; API checks (api.github.com) still go direct. Mirror sites are community-run public services and may stop at any time (gh-proxy.com has already shut down); when one fails, pick "GitHub official" on the settings page (or set `update.mirror` to an empty string) to go back to the direct connection, noting that a missing key and an empty string mean different things (missing key = default mirror). The mirror serves both the artifact and the sha256 file (same source for the check), which provides no integrity or tamper protection against the mirror itself; if you have supply chain requirements, prefer a self-hosted proxy or a trusted egress.

### Configuring update.proxy to use a local proxy

**Simplest path: dashboard Settings → Auto-update → the "Proxy" section.** Enter your local HTTP proxy address (the placeholder example is `http://127.0.0.1:7890`) and click "Check": the check tests the value in the input box and does not write any configuration beforehand. The backend probes both `github.com` and `api.github.com` through that proxy (one 1-byte lightweight request each, 10s timeout); both hosts returning any HTTP status code (including 403 rate limiting and 3xx redirects) counts as reachable, the page shows "✓ GitHub reachable via proxy (elapsed)" and saves the proxy automatically; if either host fails, the failing host and reason are shown and the configuration stays untouched. Once a proxy is saved a small "Clear" button appears next to the input box (it writes an empty string after confirmation). The rest of this section describes configuring the same key by hand.

```yaml
update:
  proxy: http://127.0.0.1:7890
```

The format only accepts values starting with `http://` or `https://`, an optional `user:password@`, a host, and a **mandatory port** (Clash 7890 / v2rayN 10809 / corporate proxy 3128); a trailing slash is stripped automatically. Values without a scheme, without a port, with a `socks*://` scheme, or with a path suffix, query, or fragment are all rejected: socks requires a third-party library and the auto-update module stays dependency-free, so it is not supported; a missing port would silently fall to port 80 and that kind of typo is rejected too. When `update.proxy` is empty (key missing or empty string) no proxy is used and the behavior matches older versions (the `HTTPS_PROXY`/`HTTP_PROXY` environment variables still apply).

**Default download source under a proxy**: once a non-empty proxy is configured, if you have never explicitly picked a download source, the default channel switches to the official site (through the proxy); after you have picked any option in the download source area (including official), saving or clearing the proxy never rewrites your choice. Once the proxy is cleared, the default channel for an unexpressed choice falls back to the mirror.

Proxy and mirror can be configured at the same time: the proxy is a transport-layer setting while the mirror only rewrites the download URL prefix; with both set, the mirror URL also goes through the proxy. With a non-empty proxy configured, the version check, the mirror probe, and the artifact and sha256 downloads all go through it; saving takes effect on the next check or "one-click update" without a restart.

**What a broken proxy looks like and how to handle it**: when the proxy is down, the periodic check records a network error in `last_error` (shaped like "query fenixsoft/fenix-harness releases/latest failed (network exception): …", with a readable reason) and retries with exponential backoff; the installed framework is unaffected. A one-click update fails at the download stage, with an error message suggesting checking `update.proxy`. Disposition: confirm the local proxy is running and the port is right, click "Check" again in the "Proxy" section, or click "Clear" to fall back to the direct/mirror channel.

### New plugins not loading after an update

When a one-click update finishes, plugins newly released in that version are registered automatically into every profile that already uses fenix plugins; plugins load **only after a restart**: restart the dsh web process, and quit the desktop edition completely (tray included) before starting it again. If a plugin still does not show up, check in this order:

1. Look at the `apply.plugins.new_plugins` section of `~/.fenix/update/status.json`: `registered` lists the registered plugins and their target directories; `failed` lists the plugins that failed to register and the reasons (for example a conflict with the installed dsh version gate; handle it per the version-gate entry in [Upgrade and migration](19-upgrade-migration.md) and retry the update). A profile whose old version root is missing is not registered at all, and the reason is noted in the update details (`apply.plugins.detail`).
2. Confirm that dsh web has been restarted, or that the desktop edition has been quit completely (tray included) and started again.
3. If it still does not show up, run `dsh plugin --profile <P> list` to check whether the plugin is in the profile: present but invisible is a host loading-side problem; absent means handle the reason recorded in `failed` and trigger a one-click update again.

To turn auto-registration off (re-registration of already-installed plugins is unaffected): `update.plugins.auto_register_new: false`.

## Manual recovery from an interrupted update

The orchestration writes every step to disk, and after a restart the orchestration process performs an **idempotent recovery** (taking over a usable staging, or rolling back when the root is missing). Only when the idempotent recovery itself fails (the error contains "manual recovery required") do you handle it by hand as below. First look at the scene:

```bash
ls <parent-of-framework-root>/            # Confirm the three shapes: whether the framework root is there, .old-* , staging-*, .update-failed-*
cat ~/.fenix/update/status.json   # the apply.failed_stage and rollback fields
```

| Scene | Meaning | Disposition |
|------|------|------|
| Framework root present, `.old-*` present, phase=failed(rollback_restored=true) | Rollback completed | No action needed; `.old-*` is cleaned up by the next successful swap |
| Framework root **missing**, `.old-<ts>` present | Interrupted after swap step ② and before ③, and recovery failed | `mv <parent>/fenix-harness.old-<ts> <framework-root>`, then bring the service back up |
| Framework root present (new version), `.old-<ts>` present, phase=failed(start) | Swap completed but the service did not come back | Choose between rolling back or accepting the new version: accept → start the service by hand and delete the extra generations other than `.old-*`; roll back → see §12.6 of the installation manual |
| `fenix-harness-update-staging-*` leftover | Interrupted during the download/assertion stage | If complete (with all manifest files) it is taken over automatically by the next orchestration; otherwise delete it directly |

After a manual recovery, run `python3 bin/fenix_update.py status` to confirm the `apply` section is consistent with the local `VERSION`, then trigger a check once more to return to the normal cycle.

## Automatic rescue for a stuck update

Mechanical orchestration has failure surfaces it cannot close out on its own (the dashboard is already down when the swap fails, the orchestration process gets killed as a process tree, the channel is wedged with status stuck at running). The framework ships a **rescue fallback**: once it detects a stuck state, it automatically spawns a fully privileged ops agent (dsh headless, danger-full-access), injects a self-contained repair task brief, and lets that agent take over and finish the update.

- **Trigger surface**: ① the orchestration's failed wrap-up point (the case where the orchestration process is still alive and can spawn); ② the dashboard's resident scan thread (one round every 15 minutes, covering the follow-up scan after the orchestration was killed, status got stuck, or the dashboard was restarted by NSSM).
- **Trigger condition**: apply=failed and the local version still lags the remote; or running/queued has been stalled for more than 1 hour with no progress. When the local version is already up to date (the user resolved it by hand) it does not trigger.
- **Storm protection**: the same incident is not spawned again within 6 hours; at most 3 times in 24 hours; a successful apply resets the counter. The state is in `~/.fenix/update/rescue-state.json`.
- **Task brief contents** (`~/.fenix/update/rescue-task-<timestamp>.md`): collect evidence → write the `.fenix/stop` flag to stop the stray service tree (no privilege escalation) → call the orchestration entry point directly with the parent directory as cwd to complete the swap → delete the flag to bring the daemon back up automatically → `nssm start fenix-dashboard` (a UAC prompt appears; **the user must be present to approve it**) → desktop-rebind → clean up → final verification. The full log is in `rescue-<timestamp>.log`, and the result summary is written to `rescue-result.md`.
- **Service enrollment**: the stop/start step also enumerates the NSSM `fenix-harness-*` project services (including projects not registered in the registry) and stops and starts them together, so the scenario where a zombie service tree locks the old root and fails the swap is fixed at the root by the orchestration itself.
- **How to turn it off**: configuring `update.enabled: false` (the auto-check switch on the settings page) disables both the automatic check and rescue spawning; the environment variable `FENIX_RESCUE_DISABLE=1` turns off rescue alone (for test/controlled environments). When the dsh CLI is not installed, rescue degrades to "write the task brief to disk", and you can execute it manually per the brief.

## Related documents

- [Upgrade and migration](19-upgrade-migration.md) — how it works, the CLI, the version gate, the desktop half-step, rollback, and data migration principles (for the full deployment manual see `docs/install.md` in the repository)
- [Help index](../README.md) — the help center's master index
- [Configuration reference, update section](../reference/09-config.md#update-auto-update) — the configuration keys for the check switch, check interval, mirror, proxy, and new-plugin auto-registration
- [Logging](../reference/11-logs.md) — daemon logs and structured events (the server-side trace of orchestration anomalies)
