# Logging

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This chapter explains who writes each log and ledger file, what format it records, how it rotates and is archived, and which one to read when troubleshooting. Fenix runs on logs: every daemon decision, every agent conversation round, every alert and disposition, and every hook execution lands in a file, so you can replay the evidence line by line afterwards.

> **What this chapter covers**: the **content semantics** of logs and ledgers: who writes them, what format they record, how they rotate and are archived, and how to read them.
> **What it does not cover**: the complete directory map of **where** files and data **live**, and non-log files such as STATE.md fields and SPEC artifact structure. For those see [Files and data map](10-artifacts.md).

All timestamps are UTC (not called out again in the `docs`).

## Overview

| Category | Location | Form | Representative files |
|------|------|------|---------|
| Daemon and process logs | `.fenix/logs/` | Append (JSON lines / text lines) | fenix-harness.log, supervisor.log |
| Agent run streams | `.fenix/runs/` | Line-by-line appended JSONL | `impl-<spec>-*.jsonl` |
| Audit logs | Top level of `.fenix/` | append-only JSONL / atomically rewritten JSON | hook_audit.jsonl, admin_alerts.json |
| Project event ledger | `.fenix/PROJECT_LOG.md` | Appended Markdown | PROJECT_LOG.md |
| Subsystem ledgers | `.fenix/<subsystem>/` | JSONL ledgers / snapshot JSON | code-review/items.jsonl, regression/last-run.json |
| Signal and state files | Top level of `.fenix/` | One-shot files, deleted once consumed | scheduling_kick/, daemon_started |

The last category is **not logs** (no history to query, deleted once consumed) and is listed only for contrast. The "write mode and reliability" of each log is summarized in the [table at the end](#write-mode-and-reliability-at-a-glance).

## Daemon logs

### fenix-harness.log — the framework's only structured runtime log

| Item | Description |
|---|---|
| Rotation | 10MB per file, 5 historical files kept (`fenix-harness.log.1` … `fenix-harness.log.5`), managed by the RotatingFileHandler in `core/logger.py` |
| Format | One JSON object per line; example and fields below |
| Writers | All components inside the daemon persist through a shared Logger; the dashboard server process does not share the Logger instance and appends across processes in the same format through `record_project_event` in `core/dashboard/data/log_index.py` |
| Consumers | AdminMonitor rule detection, the Dashboard log page and timeline, `/fenix-status`, manual forensics |
| Offset index | `logs/.idx/fenix-harness.log.offsets.json` stores the first-line offsets of 64KB blocks so the Dashboard can read tail slices of the log without scanning the whole file; built in full/incrementally by `log_index.py`, persisted atomically, and silently degrades to a full scan if the build fails |

```json
{"timestamp": "2026-09-14T09:37:33.594539Z", "level": "INFO", "component": "state_machine", "message": "Transition: evo-judge-rerun-stability blocked → reviewing", "context": {"updates": {"status": "reviewing"}}}
```

Fields: `timestamp` (UTC), `level` (DEBUG/INFO/WARNING/ERROR), `component` (the writing component's name), `message`, `context` (optional structured payload). Two special kinds of message are consumed by programs and are not ordinary logs for humans:

- `Transition: <spec> <from> → <to>` — a SPEC status transition record. When a send-back writes directly without going through the transition function, that line is absent and the Dashboard timeline rebuilds the flow nodes from this record.
- `run metrics: …` (`context.metric_type == "run_metrics"`) — the metrics summary written at each run wrap-up (duration, turns, token, cost_usd, terminal state, provider), written by `core/agent_runner/runner.py`.

### supervisor.log — watchdog lifecycle

| Item | Description |
|---|---|
| Format | Plain text lines (not JSON); example below |
| Writers | `log()` in `bin/fenixd_supervisor.py`, with the file as the only sink; the same startup redirect also funnels the daemon process's stdout/stderr into this file |
| Content | supervisor start / the hosted daemon's start, exit codes and restart actions, SIGKILL, circuit breaker markers. When troubleshooting "why did the daemon restart", look here first and then cross-check fenix-harness.log |
| Rotation | No rotation; appended continuously |

```
2026-08-26T00:54:00.551321+00:00 supervisor: daemon exited (rc=0, restart=auto, alive=86400s)
```

### Leftover files with no writer

`dashboard.log`, `dashboard-serve.log`, `stdout.log`, and `hook-restart-when-idle.log` currently have **no writer at all**. If you see them, do not treat them as active logs to troubleshoot.

## Agent run records

Each agent run corresponds to one JSONL transcript file that records every event of that run line by line. This is the framework's "flight recorder" and the only authoritative source for finding out what a given run actually did.

### Naming rules

`<prefix>-<spec>-<unix seconds>[-a<attempt>][-r<retry>].jsonl`. The mapping from prefix to agent type is maintained solely in `RUN_ID_AGENT_PREFIXES` of `core/agent_runner/run_files.py` (order-sensitive, longer prefixes first):

| Prefix | Agent | Prefix | Agent |
|------|-------|------|-------|
| `impl-` | Implementer (including fast-track) | `planner-plan-` | Plan generation |
| `verify-` | Verifier | `planner-judge-` | Plan verdict |
| `test-` | Tester | `spec-review-` | Plan review |
| `repair-` | Repairer | `code-review-` | Code review |
| `planner-` | Planner (fallback) | `code-fix-` | Review fix |
| `admin-` | Administrator | `dispute-judge-` | Dispute verdict |
| `arbiter-` | Global decision-maker | `review-` | Daily self-review |
| `maintenance-` | Maintenance lane | `impl-ocr-` | OCR parallel implementation |
| `evo-` | Self-evolution analysis | `knowledge-distiller-` | Knowledge distillation |

Exceptions: ops lane runs without a spec segment do not use the `<spec>-<unix seconds>` shape: self-evolution analysis is `evo-<unix seconds>.jsonl`, daily self-review is `review-<date>[-<n>].jsonl`, the maintenance lane is `maintenance-<scope>-<unix seconds>.jsonl`, knowledge distillation is `knowledge-distiller-<archive name>-<unix seconds>.jsonl`, and periodic code review is `code-review-<unix seconds>.jsonl` (`core/agent_runner/maintenance_runs.py`, `core/maintenance_ledger.py`, `core/knowledge.py`).

### Line types

| type | Meaning |
|------|------|
| `system` | Session framework events (subtypes: `init` initialization, `hook_started`/`hook_response` hook execution) |
| `assistant` | Model messages; `message.usage` is the source of per-turn token metering |
| `user` | CLI response events (tool_result is wrapped inside) |
| `provider_marker` | The gateway/model chain marker written before an attempt starts (spec, agent_type, provider, model, chain_index/chain_len) |
| `result` | Success terminal state (num_turns, result text, session_id, total_cost_usd); guaranteed to be the last line of the file |
| `run_metrics` | Run wrap-up metrics summary (same source as the run metrics line in fenix-harness.log) |
| `stderr` | Catch-all line for CLI stderr noise |
| `throttled-wait` | Keep-alive heartbeat while the planner waits on gateway throttling |
| `timeout_extension` / `turn_extension` | Timeout supervision / turn limit extension records |
| `transient_retry` | Gateway transient-fault backoff retry |
| `gate-blocked` | Lane gate block |
| `superseded` | Duplicate dispatch for the same spec; this run is voided |
| `cancelled` / `frozen-terminated` | Manual cancel / freeze termination (terminal lines) |
| `error` | Failure terminal state (error, exit_code); guaranteed to be the last line of the file |
| `interrupted` | Terminal state written retroactively by the dangling sweep (when the daemon finds a run stream with no terminal line during startup or at runtime) |

Events of the `thinking_tokens` kind are filtered out and never written (about 75% less noise). Terminal state determination, cost attribution, liveness detection (tail file mtime + last line type), and task completion parsing all consume this file.

### Writing and retention

Writes all go through `append_run_line` in `run_files.py`: each line does its own `open("a")` + flush, relying on O_APPEND atomicity with no cross-process lock; while a run is in progress the Dashboard can poll the file in real time to draw the timeline. Terminal runs are moved into `runs/archive/` by the daemon's 300-second retention check (`core/dashboard/data/runs.py`); the archive directory is kept bounded by two paths: when a SPEC is archived, all of its run streams (top-level and archived copies) are deleted together, and lane artifacts without an explicit SPEC (code-fix / admin-global / code-review and so on) are deleted by the daemon as a fallback once they are more than 14 days old in the archive directory. There is no count-based `runs.keep` setting (that key is a dead key and has no effect even if configured).

## Audit logs

### admin_alerts.json — alert/signal/disposition ledger

| Item | Description |
|---|---|
| Form | A single JSON array (not JSONL), read-modify-written as a whole; flock for cross-process exclusion + tempfile/rename atomic replacement; before writing back it is trimmed to the most recent **150 records** (`MAX_RECORDS` in `core/admin_store.py`), and the trimmed oldest records are moved line by line into the archive side-channel file `admin_alerts_archive.jsonl` (with its own rolling cap of 2000 records; anything evicted from there is lost for good); if the active file is corrupted it is renamed to `.corrupt-<timestamp>` for reference and writes are refused (fail-closed) |
| Per-record fields | `kind` (`signal` / `escalation` / `disposition`), `id` (12-digit hexadecimal), `created`, `handled`/`handled_at`, `severity` (critical/major/minor), `signal_type`, `spec`, `description`, `evidence` (JSON string contract), `action_taken`, `result`, `recommended_action` |
| Writers | The AdminMonitor detectors, hook failures, provider circuit breaker, stale-code detection, and so on (through the unified AdminStore entry point). The data source for the Dashboard alert banner and the "Ops records" page |

### dispute_audits.jsonl — automatic verdict audit

| Item | Description |
|---|---|
| Form | append-only JSONL + flock; before writing back it is trimmed to the most recent **500 records** (`MAX_AUDIT_RECORDS` in `core/admin_store.py`, trimming the oldest; the trail is not kept forever) |
| Per-line fields | `kind: "dispute-audit"`, `created`, `spec`, `trigger_run_id`, `judge_run_id`, `verdicts` (the full verdict JSON, per-deliverable element/verdict/reasoning), `diff` (the deliverable declaration before and after correction) |
| Purpose | The complete trail of dispute-judge automatic verdicts and declaration relocation, reviewable and reversible by a human; deliberately isolated from the human alert stream (admin_alerts.json) |

### hook_audit.jsonl — hook execution audit

| Item | Description |
|---|---|
| Form | append-only JSONL + flock, no rotation; the Dashboard reads the tail and displays it newest first |
| Per-line fields | `ts`, `spec`, `event`, `from_status`, `to_status`, `hook_id`, `action` (webhook/command and so on), `scope`, `status` (success/failure), `detail` (truncated error message), `duration_ms` |
| Purpose | The only proof of whether a hook triggered by a SPEC status transition ran and whether it succeeded |

### admin_disposition-<run_id>.json — disposition handoff file

A one-shot handoff file between the Administrator agent and the daemon: the agent writes the disposition result as instructed by its prompt, and the daemon reads it, persists it to admin_alerts.json, and deletes the file. Whatever you can see in the directory is historical instances that were not cleaned up. It is a handoff piece, not a log.

## Project event ledger

A project chronicle for humans: an appended Markdown stream with no locks and no rotation. Four kinds of writers:

| What is written | Trigger | Format |
|----------|------|------|
| SPEC lifecycle events (completion, bug send-back, scheduling derivation, and so on) | Each status node | A single-line bullet `- [YYYY-MM-DD HH:MM UTC] 🐛/✅ …` |
| Blocker inspection report | The inspection finds a block (1-hour throttle) | A `### ⚠️ Blocker Report — <timestamp>` section + one bullet per spec |
| Daily statistics report | Daily scheduling | A full report section separated by `---` |
| task-reflow trace | Task reflow | `- [时间戳] 回炉(task-reflow, 来源=…)：…` |

Note that it is **an append stream, not a source of state**: for a SPEC's current status, STATE.md is authoritative; this file only answers "what happened when".

## Subsystem ledgers

### cost/ — ops lane token accounting

`code_review_tokens.json` and `self_review_tokens.json`: per-run token cost records for ops lanes that have no spec dimension (code review, daily self-review, self-evolution analysis). Format `{"date": …, "runs": [{"agent_type", "date", "timestamp", "input_tokens", "output_tokens", "cost_usd"}…]}`, read-modify-written as a whole inside flock. Run costs attributable to a spec are not here (they are on the run stream and STATE.md side).

### code-review/ — code review workspace

| File | Role |
|------|------|
| `items.jsonl` | Review findings ledger (the authoritative store): `item_id`, `file`/`line`, `severity`, `category`, `title`/`description`/`suggestion`, `fingerprint` (dedup fingerprint), `status` (`open` / `in_spec` / `resolved` / `ignored`; `fixing` is a stage of batch fixing, not an entry state), `first_seen_at`/`last_seen_at`, `review_id`. Upserted and deduplicated by fingerprint, with flock + atomic replacement |
| `manifest-<run_id>.json` | The review scope declaration the framework writes before dispatch (scope, files[], window_start); the authoritative source of the review progress total |
| `out-<run_id>.jsonl` | The findings stream the review agent appends file by file (persisted incrementally); read after the run ends and merged into the items.jsonl ledger |
| `out-<run_id>-b<N>.jsonl` | The fix shard artifacts of code-fix in-batch parallelism (one shard per batch, N in ascending numeric order; look-alike files without a `-b<positive integer>` suffix are not consumed, and `shard_paths` in `core/code_review.py` is the only entry point for shard discovery) |
| `fix-progress.json` | Auto-fix batch progress (done/total); entry-level progress and startup_stage are synthesized by the read side |
| `fix-deferred.json` | WIP defer ledger (eight fields: worktree/branch/tip_sha/item_ids/fixed_ids/defer_count/first_deferred_at/last_overlap; a 90-minute / 6-time dual-gate budget) |
| `fix-failed.json` | Batch failure archive (fail_count budget; at 3 a one-time alert hands it to a human; released after human handling via `core.code_fix.release_failed_batch`) |
| `code_review_request_result.json` | Manual trigger acceptance receipt (three states `started` / `dropped` / `failed` + an acceptance window marker) |
| `batch_N.json` | An intermediate artifact of the agent splitting batches on its own; not a contract artifact, the framework does not read it |

`code_review_state.json` at the same level (`last_run_date`) is scheduling dedup state, not a log.

### evolution/ — self-evolution ledger

`items.jsonl` is the entry state machine, updated idempotently by id; `state.json` records the per-project analysis watermark; `drafts/<id>/` stages SPEC drafts. For semantics see [Files and data map](10-artifacts.md#fenixevolution-self-evolution-artifacts).

### regression/ — full regression artifacts

| File | Role |
|------|------|
| `junit.xml` | The JUnit XML produced by the regression command itself (path declared by `regression.output` in verify.yaml); the framework deletes the old file before starting and parses it after finishing |
| `junit.xml.log` | The regression subprocess's stdout persisted to disk; while running, the framework tails it to extract the pytest progress percentage |
| `last-run.json` | The **single snapshot** of the latest regression result (overwriting, no history kept): status, cmd, output, start/end time, total/passed/failed/errors/skipped, failures[], long_tests[] |
| `state.json` | `last_run_date` same-calendar-day dedup state |

For semantics see [Files and data map](10-artifacts.md#fenixregression-full-regression-artifacts).

### Verification lane artifacts (verify-progress/ and verify-serving/)

Verification progress (`<spec>.json`), scenario reports (`report.json`), per-round tokens (`tokens.json`), judge attribution (`judge_attribution.json`), and the registry and boot logs of the system under test (`verify-serving/servers.json`, `<spec>-boot.log`; read the last 2KB to trace the cause when a liveness probe fails) belong to the [Verification system](../guides/05-verification.md) chapter and are not expanded here.

## Write mode and reliability at a glance

| File | Write mode | Lock / rotation / retention |
|------|---------|-----------------|
| fenix-harness.log | Append (JSON lines) | RotatingFileHandler 10MB×5; cross-process O_APPEND from the dashboard |
| supervisor.log | Append (text lines) | No rotation |
| runs/*.jsonl | Line-by-line open+flush append | O_APPEND atomicity; terminal runs moved to archive; cleanup on SPEC archive + 14-day fallback for orphaned artifacts |
| hook_audit.jsonl / dispute_audits.jsonl | append-only | flock (`.lock` file), no rotation |
| admin_alerts.json | Read-modify-write as a whole (atomic replacement) | flock + trim to the most recent 150 records + preserved copy on corruption |
| STATE.md and the *.json state files | Atomic rewrite via tempfile + rename | Their own flock; a leftover `.tmp` is a crash trace |
| PROJECT_LOG.md | Appended Markdown | No lock, no rotation |
| cost/, code-review/, evolution/ ledgers | Read-modify-write with atomic replacement (JSONL ledgers are rewritten as a whole) | Their own flock |

Design intent: **logs are append-only** (history preserved, replayable) and **state is atomically rewritten** (consistency preserved, recoverable); the two are never mixed. Companion files such as `.tmp`, `.lock`, and `.corrupt-*` are traces of the corresponding mechanism; do not delete a `.lock` that is in use by hand.

## How they differ from signal files

The following files look like logs but **only carry a one-shot signal, deleted once consumed or overwritten with state**, with no history to query: `scheduling_kick/<spec>.json` (instant dispatch wake-up), `admin_invoke_request.json` (Admin invocation), `regression_request.json` (manual regression trigger), `code_fix_request.json` (manual auto-fix authorization), `spec_delete_request.json` (asynchronous SPEC delete acceptance), `restart_request` (a touch-type restart request with no extension), `daemon_started` (latest start time), `daemon.lock`/`lifecycle.lock`/`full-suite.lock` (mutex locks), `recovery_watch.json`, and `self_review_state.json`/`code_review_state.json`/`regression/state.json` (scheduling dedup watermarks). For their semantics see [Files and data map](10-artifacts.md).

## Troubleshooting entry quick reference

| Question to answer | Where to look |
|--------------|--------|
| Why the daemon/supervisor restarted | supervisor.log, cross-checked against ERRORs at the same time in fenix-harness.log |
| Why a SPEC's status changed | Search fenix-harness.log for `Transition: <spec>` (the same source as the timeline) |
| Which step a run is stuck at / how many tokens it spent | The tail events of `.fenix/runs/<run_id>.jsonl` + the `run_metrics` line |
| Why an alert fired and what the automatic disposition did | The entry with the matching id in admin_alerts.json (evidence + action_taken) |
| Whether a hook ran successfully | The tail of hook_audit.jsonl |
| Whether an automatic verdict is trustworthy and what it changed | The line with the matching judge_run_id in dispute_audits.jsonl |
| What happened on a given day | The PROJECT_LOG.md timeline (for exact status, STATE.md is authoritative) |
| How much the ops lanes cost | cost/*.json |

For the complete symptom → cause → fix handbook see [Troubleshooting](../runbooks/12-faq.md).

## Related documents

- [Files and data map](10-artifacts.md) — A locating map of every file
- [Governance and safeguards](../guides/07-governance-safeguards.md) — Alert severity levels and disposition semantics (upstream of admin_alerts.json)
- [Verification system](../guides/05-verification.md) — Verification artifact semantics
- [Troubleshooting](../runbooks/12-faq.md) — Fixes organized by symptom
