# Upgrade and migration

> Last updated: 2026-12-21 ｜ Applies to: ≥ v0.2.31

This page gives the operating sequence for each of the following: upgrading the Fenix Harness version, migrating configuration and data, handling breaking changes, and rolling back. For the initial installation see `docs/install.md` in the repository (the deployment manual); for symptom-level troubleshooting of a failed update see [Auto-update troubleshooting](13-self-update.md) (this page focuses on the sequence of actions, that one on failure causes).

## Upgrade path quick reference

| Your form | How to upgrade | Entry point |
| --- | --- | --- |
| Artifact form (the framework root has a `VERSION` file) | Auto-update engine: periodic check → one-click apply | Dashboard "Auto-update" tab / `bin/fenix_update.py` |
| Source form (git clone) | Manual `git pull` | Command line in the framework directory |

Form detection: `read_framework_version` reads the `VERSION` file in the framework root; if it is missing or unreadable, you are on the source form. The "Auto-update" tab shows which form you are on, and the one-click update button does not appear for the source form.

## Upgrading the artifact form

### 1. Check (automatic, nothing to do)

The daemon runs a low-frequency periodic check (by default once every 24 hours, with the first check about 5 minutes after startup): it reads the local `VERSION` and queries GitHub `releases/latest` (an anonymous direct query; for a private repository it falls back to the local gh CLI / git credential credentials, used read-only, and never writes the token to disk). The result is persisted in `~/.fenix/update/status.json` (shared idempotently by multi-project daemons); a failed check silently keeps the reason and retries with exponential backoff (1h/2h/4h… capped), without bombarding you with alerts.

### 2. Prompt and confirmation (the human half-step)

The "Auto-update" tab on the Dashboard settings page shows the current/remote versions and the time of the last check; when an update exists, a "one-click update" button appears, and **it runs only after you click it and confirm a second time**.

### 3. Apply (one-click orchestration)

After you click, the framework runs the following orchestration (progress lands in the `apply` section of `status.json`, the audit in `audits.jsonl`):

1. Download the Release artifact + strict sha256 check → unpack into a staging directory next to the framework → assert against the artifact integrity manifest.
2. Refuse to proceed while in-flight runs exist (wait for the runs to finish and try again).
3. Stop every service process (each project's daemon unit + the dashboard unit).
4. Keep the old framework directory as a sibling `fenix-harness.old-<timestamp>` rollback copy.
5. Move staging into place in situ (**the framework root path does not change**, so the existing projects' `.fenix/` skeletons and skills symlinks all remain valid).
6. Start every service again in reverse order.

dsh-plugins is updated in step as well. The new version is unpacked next to the old plugin directory, and the fenix plugins pointing at the old directory in each CLI-manageable profile are re-registered automatically (non-fenix plugins are not touched); auto-registration of new-release plugins then follows: every plugin that exists in the new version root but not in that profile's old version root is registered, one by one, into each profile that already uses fenix plugins. The judgment is made only against the profile's own old version root; plugins that were already in the old root but that you never registered stay uninstalled. A single registration failure (most commonly a conflict with the installed dsh version gate) is only recorded in the result and does not block the update. The desktop profile's assembly entries for the new plugins are filled in by the relink flow (see the desktop section below).

The registration result lands in the `apply.plugins.new_plugins` section of `status.json` (`registered` lists the registered plugins and their target directories, `failed` lists the failure reasons), and the update completion summary also lists the registered plugins. New plugins load **after a restart**: restart the dsh web process, and quit the desktop edition completely (tray included) before starting it again. If you do not want auto-registration, set `update.plugins.auto_register_new: false` in the configuration (see the [configuration reference](../reference/09-config.md#update-auto-update)).

### CLI usage (deployments without a Dashboard)

```bash
cd <framework-root>
python3 bin/fenix_update.py check    # Synchronous check that writes the state back (0 = update available/success, 1 = already up to date, 2 = failed)
python3 bin/fenix_update.py apply    # Trigger the one-click update (detached orchestration process; returns once accepted)
python3 bin/fenix_update.py status   # Show the status summary (--json prints the full state)
```

## Upgrading the source form

```bash
cd <framework-root> && git pull && python3 install.sh   # Re-run the installation when dependencies change (idempotent)
```

The source form does not take part in auto-update. Before upgrading, confirm that the working tree is clean (commit or stash any local changes first); after upgrading, restart the project daemon and the dashboard for the change to take effect.

## Data and configuration migration

The principle for data during an upgrade (swap) is **"keep it in place, zero migration"**; there is no data relocation step:

| Data | Location | Behavior during the swap |
| --- | --- | --- |
| Project runtime | Each project's `<root>/.fenix/` | **Zero rewriting** (the framework root path does not change, so skeletons and symlinks stay valid) |
| User-level configuration | `~/.fenix/config.yaml` | **Zero rewriting** (including the Provider apikey and the update section) |
| Update state and audit | `~/.fenix/update/` | Accumulates across versions (`~/.fenix/` does not migrate when the framework directory is swapped) |
| dsh plugins | New version next to the old plugin directory + profile link re-registration + new-release plugin auto-registration | Non-fenix plugins are not touched |
| Rollback copy | `<parent-of-framework-root>/fenix-harness.old-<timestamp>` | Only one generation is kept |

**Cross-version semantic changes do not migrate configuration automatically**: keys in `.fenix/config.yaml` that were deprecated or renamed are handled according to each version's configuration loading behavior (unknown keys are ignored or flagged by validation, depending on the behavior within that version); on the first startup after an upgrade, read the configuration warning lines in the daemon log and correct things per the [configuration reference](../reference/09-config.md). The specific breaking-change items ship with each version's release notes; this page does not maintain a per-version list.

## Handling breaking changes

### Version gate conflict (peerDependencies)

If, after an update, a new plugin conflicts with the installed dsh version gate, the plugin mount failure surfaces in the update result; there is **no automatic pass-through**. Follow the instructions to accept the risk explicitly and reinstall:

```bash
dsh plugin --profile <P> allow-version <pkg>@<version> --dsh-version <installed-dsh-version> --accept-risk
```

### desktop profile (dsh desktop edition)

The desktop edition's `desktop` profile is managed exclusively by the Electron app, and `dsh plugin` refuses it outright. The update orchestration completes the desktop relink automatically: it rewrites the links pointing at the old plugin directory to the new version root, fills in the dependency and loading entries for newly released plugins under the same judgment, runs `pnpm install` to rebuild the links, and verifies each plugin's exports. A relink failure does not block the update; the result notes that the next update retries automatically, and the update page also keeps a **one-click relink button** for a manual retry (non-fenix plugins are not touched; the old version root is handled by the retention rules). After a relink or an entry fill-in, **quit the desktop edition completely (tray included) and start it again** to load it.

### Framework version and project state compatibility

After an upgrade, old projects' `.fenix/STATE.md` and runtime files are read with backward compatibility; if there were in-flight runs before the upgrade, auto-update refuses to proceed (preflight), and **you neither need to nor should clear state by hand to accommodate the upgrade**.

## Rollback

### Automatic rollback

The orchestration has a built-in failure rollback: when a stage such as the download check or the staging assertion fails, it cleans up staging automatically and leaves the old version untouched (the reason is kept in `status.json`).

### Manual rollback (something went wrong after a successful swap)

Every successful swap keeps one generation of rollback copy (`fenix-harness.old-<timestamp>`). When something goes wrong after an update and you need to roll back immediately:

```bash
# 1. Stop the services (systemd system-level hosted instances; check the actual unit names with systemctl list-unit-files 'fenix-harness-*')
systemctl stop 'fenix-harness-*.service' fenix-dashboard.service
# 2. Swap the old version directory back (move the current framework root aside, rename the rollback copy back to the original name; the path must not change)
mv <framework-root> <framework-root>.update-failed-manual
mv <parent-of-framework-root>/fenix-harness.old-<timestamp> <framework-root>
# 3. Bring the services back up
systemctl start 'fenix-harness-*.service' fenix-dashboard.service
```

If you need to upgrade again after rolling back, fix the problem that caused the rollback first (see [Auto-update troubleshooting](13-self-update.md)) and then retry.

## Related documents

- §12 "Updates and version evolution" of the deployment manual `docs/install.md` is the original description of the upgrade mechanism (how it works and the configuration keys)
- [Auto-update troubleshooting](13-self-update.md) — reading the status.json fields, common failure causes (rate limit / private repository credentials / Windows file locks / in-flight run refusal), manual recovery from a half-applied update state after an interrupted update, the rescue agent
- [Troubleshooting](12-faq.md) — runtime problems related to upgrading (the gap during a daemon restart, the restart drain window)
- [Configuration reference · update](../reference/09-config.md#update-auto-update) — the `update.enabled / interval_hours / mirror / plugins.auto_register_new` configuration keys
- [Security and privacy](../guides/17-safety-privacy.md) — the data boundary of the update check (anonymous query, credentials used read-only)
