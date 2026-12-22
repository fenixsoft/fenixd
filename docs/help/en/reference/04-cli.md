# CLI guide

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page explains each `/fenix-*` command: when to use it, how to trigger it, and what it produces. It lists the purpose of each helper script under `bin/` and explains what the daemon managed states mean. Fenix provides 8 `/fenix-*` slash commands (skills) plus a set of `bin/` helper scripts. The former cover the full day-to-day flow, from proposing a requirement and checking status to the final approval; the latter are the low-level tools that support those commands and the daemon.

## /fenix-* commands

### /fenix-new — Propose a requirement and create a SPEC

Use it when you want to propose a new requirement. You can either type `/fenix-new <requirement description>` explicitly or simply describe what you want to build in natural language, and Claude Code enables this skill automatically. The command first clarifies the requirement with you, then generates proposal (requirement background), design (detailed design), and tasks.md (task list) in that order, creates the `spec/changes/<name>/` directory, and sets the SPEC to `drafted`. The final output is a complete SPEC document set plus the corresponding entry in STATE.md.

```
/fenix-new I want to build a user authentication feature
```

### /fenix-prototype — UI prototype confirmation loop

Use it when you want to confirm the interface intent before the SPEC is drafted. When /fenix-new decides that a requirement involves a large-scale interface change, it also proposes entering this loop (whether to produce a prototype is up to you). The command uses the project's real component library to generate a high-fidelity single-file HTML prototype with real components and fake data (when the component library is unavailable it falls back to a pure HTML/CSS look-alike, explicitly labeled "visual reference, not binding"), serves it to your browser through the fenix dashboard, and lets you click blocks to annotate them while the agent revises the prototype iteratively within the session until you explicitly approve. Once approved, the prototype is stored as the SPEC's UI source of truth (`specs/<spec>/prototype/`) and becomes binding for later implementation and review.

```
/fenix-prototype Create a prototype for the list page requirement that is about to be proposed
```

### /fenix-setup — Initialize and start

Use it the first time you enable Fenix on a project. The command checks that the Python/Git/systemd dependencies (plus the claude CLI and PyYAML) are ready, creates the `.fenix/` directory and configuration, generates `.fenix/config.yaml` (it runs fenix-init idempotently to generate or complete the full project skeleton; an already initialized project only gets the missing items filled in, so you never need to run an initialization command separately), and finally starts the Fenix Harness daemon. When it finishes you have a working Fenix environment.

```
/fenix-setup
```

### /fenix-status — Status panel

Use it when you want a quick picture of overall project progress. The command reads STATE.md and the daemon state, then prints a one-sentence summary plus a status table of every SPEC so you can see at a glance whether everything is done, in progress, stuck, or the daemon has stopped. The output is detailed and complete, with no ASCII decorative banners.

```
/fenix-status
```

### /fenix-approve — Approve and push

Use it after a SPEC completes verification and enters `done`. The command walks you through reviewing the completed SPEC; once you confirm manually it runs git push to the remote repository and the status moves from `done` to `pushed`. This is the **only human gate** in Fenix. Whether the step is manual is controlled by `gates.approve_mode` in `.fenix/config.yaml`: `manual` means human approval, `auto` pushes automatically and skips confirmation.

### /fenix-dashboard — Web Dashboard

Use it when you want to monitor through a graphical interface. The command resolves the framework directory, starts the dashboard process (or reuses an existing one), registers the current project, and finally prints an access URL (`http://localhost:<port>`) you can paste straight into a browser.

### /fenix-process — Check SPEC progress

Use it when you want to track the detailed progress of a SPEC. The command reads the SPEC's tasks.md checkbox progress, the Fenix Harness timeline, and the workspace state, and consolidates them into a progress report.

```
/fenix-process my-feature
```

### /fenix-docs — Write and revise the help docs

Use it to add, rewrite, or translate help documents, attach screenshots or facade diagrams, or sync documentation changes to the website. The command first walks the agent through the background and trade-offs recorded when the docs were finalized (ADR-409), the writing contract, and the style rules, then delivers against a checklist: the Chinese page and its `en/` counterpart in the same batch, screenshots in English at 1080p with trimmed borders, SVG facade diagrams with no color literals, captions starting with "Figure N", and finally regenerated `llms.txt` and `manifest.json` plus a clean run of the docs linter. When a release is needed it reminds you to push Fenix Harness first and then trigger the website build.

```
/fenix-docs add a section on integration verification to the verification guide
```

### /fenix-archive — Archive a completed change

Use it after a SPEC has gone through its full lifecycle. The command moves the `spec/changes/<name>/` directory to `spec/archive/YYYY-MM-DD-<name>/`, commits the archived artifacts to git automatically, migrates the change's STATE.md entry to the archived list in `.fenix/STATE.archive.md`, and prints the archived directory location when done.

## bin/ helper scripts

| Script | Purpose |
|------|------|
| `fenix_dashboard.py` | Unified Dashboard entry point (--serve Web / --tui terminal / --add-project registration) |
| `fenix_spec.py` | Native SPEC generation CLI (provides the new change/status/instructions/lint subcommands, outputs JSON, and is called by fenix-new; `lint --change <name>` runs the full promotion lint pre-check on the draft directory: the five checks share one implementation with the engine's promotion, the JSON output lists the violations, and the exit code is 1 when there are violations) |
| `fenix_process.py` | Shows the detailed progress of a given SPEC |
| `fenix_session.py` | Queries the project run state and systemd unit name (`running`/`path`/`unit`; the `name` subcommand is not supported, and calling it returns guidance to use the systemd unit name instead) |
| `migrate_to_systemd.py` | One-shot migration orchestration from tmux-hosted existing deployments to systemd units (dry-run rehearsal by default; `--execute` performs the real switch as a manual step) |
| `fenixd_supervisor.py` | Daemon hosting entry point (the framework daemon is hosted by the supervisor and started by the systemd unit) |
| `fenix_cli.py` | SPEC operations subcommands: `promote` (promote a draft) / `reflow` (reflow a verified SPEC back to ready) / `activate` (manually activate a pending-activation SPEC) / `review` (re-review), all supporting `--project <path>` |
| `fenix_status.py` | One-sentence project status summary + per-SPEC status table (the implementation behind `/fenix-status`) |
| `fenix_verify_contract.py` | Validates the verify.yaml contract shape (automatic inference matching of prepare/serve/ready against the scenario set kind) |
| `ocr_review.py` | Entry point for the wrap-up code quality review (an ocr wrapper called by the implementer when `verify.impl_code_review` is on) |
| `run_full_suite.py` | The only bounded entry point for the full regression (host-level lock + timeout control; shared by periodic regression and manual triggers, never run `pytest tests/` bare) |
| `fenix_archive.py` | Archives a completed change to the archive directory |
| `launch-chrome-extension.js` | Launches the Chrome extension (for verification) |
| `test_for.py` | Verification helper script |
| `fenix_detect_artifacts.py` | Purely local detection of build artifact paths (prints candidate JSON by default, `--write` idempotently writes `.fenix/config.yaml`; the one-step call /fenix-setup uses to detect artifact paths) |
| `dsh_acceptance.py` | One-click acceptance for the dsh channel (three modes: `fixture` fixtures / `smoke` fake-endpoint smoke test / `accept` real acceptance, with fail-loud evidence verdicts) |
| `analyze_run_latency.py` | Batch latency analysis of historical run transcripts (histogram of API round-trip samples, sorted by p90 descending, long-tail runs first) |
| `probe_prompt_cache.py` | Gateway prefix-cache capability probe (two rounds of requests with cache_control, judges whether cache hits are reusable) |
| `fixture_scheduling_showcase.py` | Supplies the scheduling-showcase verification fixture (used by the verify.yaml prepare step, idempotent rebuild/baseline write-back) |
| `gen-route-map.py` | Reference implementation of the route map generator (API/SPA route map for this repo's dashboard, an example of the generator protocol) |

### Managed state (managed / unmanaged / stopped)

The only supported way to start the daemon is through hosting by `fenixd_supervisor.py` (both step 7 of `/fenix-setup` and the "Start" button on the Dashboard project page bring it up this way). It is carried by the systemd unit `fenix-harness-<project name>-<hash>.service` (`systemctl enable --now`, with `Restart=on-failure` so a crash is pulled back automatically and it starts on boot). The daemon is a child process of the supervisor, and systemd watches the supervisor, not the daemon. When the supervisor detects `.fenix/restart_request` it sends SIGTERM to the daemon and brings it back up automatically, which is its sole restart responsibility. Stopping means "write `.fenix/stop` + SIGTERM the daemon, then the supervisor wraps up and exits"; when the unit is installed this goes through `systemctl stop --no-block` + polling for up to 30s + a snapshot-based kill sweep to finish. To inspect the scene: `journalctl -u <unit>` (supervisor logs are also in `.fenix/logs/supervisor.log`). The daemon run state has three values:

| Managed state | How it is decided | Meaning |
|--------|------|------|
| `managed` | Both supervisor and daemon are running | The daemon is hosted by the supervisor, so file signals such as restart_request and approval pushes have a consumer |
| `unmanaged` | A daemon process exists but no supervisor | A bare daemon (an existing project that was never put under hosting); nobody consumes file signals, so you need to restore hosting through "Install hosting" on the Dashboard project page or `/fenix-setup` |
| `stopped` | Neither exists | The daemon is not running |

## Choosing an execution mode

When a SPEC is proposed (/fenix-new), its complexity is evaluated against four dimensions. The agent gives an explicit mode recommendation, and after you confirm it the value is written to the `mode` line of the SPEC's `.spec.yaml`. The daemon assigns the lane according to the declared mode; existing SPECs without a `mode` line are all treated as `full`:

| Dimension | full mode | fast-track mode |
|------|-----------|-----------------|
| **Impact** | Cross-module, affects existing flows | Single-point small change, does not touch core paths |
| **Number of modules** | 2+ modules / cross-service | Within 1 module |
| **UI / migration** | Involves UI interaction, database/config migration | No UI, no data migration |
| **Expected scenarios** | Many (state machine/concurrency/regression involved) | Few (≤3 verification scenarios) |

A simple result leads to a fast-track recommendation: a single agent completes implementation and verification in one pass, which is faster and cheaper. A complex result leads to full: several agents implement in stages with independent verification.

## Related documents

- [Quick start](../getting-started/01-quick-start.md) — Hands-on end-to-end walkthrough
- [Core concepts and architecture](../getting-started/02-concepts.md) — Agent roles and how the modes work
- [Key configuration](09-config.md) — Switches such as gates.approve_mode
- [API reference](18-api-reference.md) — The Dashboard HTTP API list (and its boundary with the command-line channel)
