# Files and data map

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This chapter gives the complete file map of a Fenix project: where state, records, logs, and artifacts live, what each STATE.md field means, and a lookup table for where to look when something goes wrong.

> **What this chapter covers**: **where** state and data **live**: the directory layout, STATE.md fields, SPEC artifacts, run records, and the paths and purposes of files such as alerts and todos.
> **What it does not cover**: the **content semantics, format, rotation, and archiving of logs**. For who writes a given log, what format it records, and how to read it, see [Logging](11-logs.md).

## Project root directory

```
<project-root>/
  .fenix/              # Framework runtime directory (safe to regenerate)
    config.yaml        # Project-level configuration (overrides user-level ~/.fenix/config.yaml)
    STATE.md           # Status and metadata of all SPECs
    verify.yaml        # Verification contract (prepare/serve/ready)
    verify-progress/   # Verification artifacts
      <spec>.json      # Verification progress summary for that spec
      <spec>/          # Per-spec verification directory
        report.json            # Verification report (summary + scenarios)
        test_scenarios.json    # Frozen verification scenario list
        parallel_plan.json     # Parallel authoring state machine (dispatched→completed/failed/cancelled/frozen→consumed)
        fastlane_decision.json # fastlane admission/fallback decision record
        quality-gates.json     # Quality gates persisted as three items (only the nested {"gates":...} shape is valid)
        verdict_cache.json     # judge verdict fingerprint cache (prunes the re-verification scope in repair rounds)
        screenshots/           # Scenario screenshots (including failure screenshots)
        <spec>.json            # Per-scenario progress
    runs/              # Agent run records (streamed JSONL)
      impl-<spec>-*.jsonl       # Implementer run events
      verify-<spec>-*.jsonl     # Verifier run events
      admin-*.jsonl             # Administrator disposition runs
      evo-*.jsonl               # Framework self-evolution analysis run events (when self-hosted)
      ...                       # Other agent types
    logs/              # Framework logs
      fenix-harness.log         # daemon rolling log (10MB×5 rotation; format in the logging chapter)
    architecture/      # Project architecture diagram artifacts (gitignored; self-contained HTML per project)
    scheduling_kick/   # Instant wake-up signal directory (one file per SPEC, deleted after consumption)
    code-review/       # Periodic code review and auto-fix artifacts
      items.jsonl              # Review findings ledger (open/in_spec/resolved/ignored)
      out-<run_id>.jsonl       # Per-file results of a review run
      out-<run_id>-b<N>.jsonl  # code-fix fix shard artifacts (in-batch parallelism, single writer persists)
      fix-progress.json        # Auto-fix batch progress
      fix-deferred.json        # WIP defer ledger (90min/6 dual-gate budget)
      fix-failed.json          # Batch failure archive (fail_count budget; alert at 3)
      code_review_request_result.json  # Manual trigger acceptance receipt (started/dropped/failed)
    admin_alerts.json  # Alert and disposition records
    hook_audit.jsonl   # hook trigger and execution audit (append-only)
    admin_invoke_request.json   # Admin invocation request signal (cleared once the daemon picks it up)
    spec_delete_request.json    # SPEC delete acceptance signal (stops asynchronously when agents are running)
    code_fix_request.json       # Manual "auto-fix" whole-chain authorization signal (cleared after consumption)
    restart_history.jsonl       # Self-healing restart history (ts / self_triggered / streak)
    supervisor_fused            # supervisor startup-failure circuit breaker marker (restart to recover after manual deletion)
    supervisor_runtime.json     # supervisor runtime self-report (pid / script_hash / started_at)
    todo.md            # Daily todo/self-review list
    evolution/         # Framework self-evolution artifacts (gitignored, not deliverables)
      items.jsonl      # Entry state machine (one entry per line, idempotent updates by id)
      state.json       # Per-project analysis watermark (last_analyzed_at / last_run_id)
      drafts/<id>/     # Staged SPEC drafts (moved out to spec/changes/ once accepted)
      out-<run_id>.json        # Analysis run contract artifact (deleted after being read)
    PROJECT_LOG.md     # Project log (event timeline)
  spec/                # SPEC workspace
    changes/           # Active changes
      <spec>/          # One SPEC
        proposal.md    # Requirement background
        design.md      # Detailed design
        tasks.md       # Task list (- [x] progress)
        specs/         # Capability specs (help-docs/spec.md and so on)
        verification-report.md  # Verification report in Markdown
      archive/         # Archive (YYYY-MM-DD-<name>/)
```

## STATE.md fields explained

Each SPEC occupies one entry in STATE.md, in this format:

```markdown
### <spec-name>
- status: ready            # Lifecycle status (one of 11)
- priority: 5              # Priority 1-9 (P1 is the highest)
- created: <ISO 8601>      # Creation time
- updated: <ISO 8601>      # Last update time
- start_after: <ISO8601|manual|null>   # Scheduled pickup (manual = pending manual activation, never expires)
- frozen_until: <ISO8601|null>         # Scheduled unfreeze time (unfreezes automatically when due)
- impl_run_budget_override: <int|null> # per-spec implementation attempt budget override (clamped by agents.impl_run_budget_max)
- implementer_run: <run-id|null>   # Latest implementer run ID
- tester_run: <run-id|null>        # Latest verifier run ID
- reviewer_run: <run-id|null>      # Latest plan review run ID (always set in the reviewing state)
- branch: <branch|null>    # Current/latest worktree branch
- error: <msg|null>        # Error message (block reason/freeze reason)
- depends_on: <null>       # Other specs this depends on
- total_duration: <null>   # Cumulative duration
- frozen: <true|false>     # Whether manually frozen
- _review_attempts: N      # Plan review attempt count (internal field, limit 3 including the first)
- _impl_run_budget_used: N # Implementation attempt budget used (internal field)
- _retry_count: N          # Retry count (internal field)
- _merge_streak: N         # Consecutive merge failure count (internal field)
- _token_warn_80: <bool>   # Token budget 80% alert sent marker
- _token_alert_100: <bool> # Token budget 100% alert sent marker
```

**Internal fields (`_` prefix)**: all `_`-prefixed fields are **passed through and persisted unconditionally** (the serialization logic in `core/state_machine.py`), and `core/state_machine.py` is the authority for the complete set. The key observable ones:

| Field | Meaning |
|------|------|
| `_verify_redo_count` | Restart re-verification budget used (`agents.verify_redo_budget`; exceeding it freezes with `verify_redo_exhausted`) |
| `_verify_fail_rounds` | Consecutive verification failure rounds (the three-round circuit breaker criterion) |
| `_frozen_hold` | Freeze hold marker (set after a freeze terminates the running agent) |
| `_cancelled_hold` | Cancel hold marker (the deliberate wait after a manual cancel) |
| `_env_block_rounds` | Consecutive env-block rounds (freeze escalation at ≥2 rounds) |
| `_inconclusive_attempts` | Shared count for the two env-exemption defense lines (silent re-dispatch limit default 2 / escalation threshold default 4, both adjustable through `verify_engine.inconclusive_*`) |
| `_infra_failure_count` / `_verify_infra_rounds` | infra failure observation (not counted toward freeze decisions) |
| `_infra_refunded_run_ids` | Idempotent list of budget-refunded infra verification runs |
| `_fastlane_fail_streak` | Consecutive fastlane failure count (falls back for the whole round at 2) |
| `_review_skipped_result` | Result sidecar when the review wrap-up is overtaken by concurrent progress (`<status>@result-path=<path>`) |
| `_recovery_resume` | Resume-on-preserved-branch marker (consumed once) |
| `_repair_awaiting_remerge` | Marker that repair succeeded and a re-merge into the main tree is pending |
| `_merge_retry_pending` | Bounded deferral accounting for the merge-back in-flight guard on the spec directory |
| `_judge_rerun_count` | Cumulative judge re-verdict count (spec-level limit 5) |
| `_impl_gate_task_rejections` | Count of wrap-up guard rejections of the task sheet declaration shape |

> For status values and transition rules see [Lifecycle and state machine](../getting-started/03-lifecycle.md).

## SPEC artifacts and Deliverables declaration section

proposal.md, design.md, tasks.md, and specs/ are the change artifacts of the spec-driven flow. The **Deliverables** YAML section of tasks.md declares which files the change delivers or modifies; it is the criterion for the wrap-up guard (deliverable gate), and a newly delivered file that is omitted is caught by the guard. The `- [x]` checkbox state in tasks.md is the task progress, and it is what both `/fenix-process` and the Dashboard read.

## .fenix/runs/ run records

Each run corresponds to one `<agent>-<spec>-<timestamp>.jsonl` file: the `impl-` prefix is the implementer (including fast-track), recording every tool_use, message, and result; the `verify-` prefix is the verifier. To find out what the latest run was doing, sort by file mtime to find the newest jsonl and look at its last few events.

Retention semantics: the lifecycle of run artifacts is bound to the SPEC lifecycle. While the SPEC is not archived, the artifacts stay reviewable (terminal runs in the active directory are moved into `archive/` periodically by the daemon, and the timeline and run history include archived entries); archiving the SPEC cleans them up (both the top-level and archived copies for that SPEC are deleted, the timeline's run nodes disappear with them, while status nodes and the terminal duration/cost summaries are unaffected); lane artifacts without an explicit SPEC (code-fix / admin-global / code-review and so on) are cleaned up by the daemon as a fallback once they are more than 14 days old in the archive directory. There is no count-based `runs.keep` setting (that key is a dead key and has no effect even if configured).

## .fenix/evolution/ self-evolution artifacts

When the framework is self-hosted (`PROJECT_ROOT == FRAMEWORK_ROOT`), the self-evolution chain (see [Configuration reference](09-config.md#self_evolution-framework-self-evolution)) stages all of its intermediate artifacts in `.fenix/evolution/`:

| File | Semantics |
|------|------|
| `items.jsonl` | Entry state machine: one entry per line (`id` / the original four fields / `verdict` / `analysis_md` / `spec` / `status` / `decided_*`). Status flow `pending` (awaiting decision) → `accepted` / `auto_accepted` (accepted / auto-accepted) / `rejected` (rejected); `analyzed` (judged not to need a project); `draft_failed` (draft generation failed); `accept_failed` (acceptance failed, retryable). Only one record is kept per `id` (updated rather than appended), and the set of `id`s is the authoritative source for deduplication |
| `state.json` | Per-project analysis watermark: `{"<project>": {"last_analyzed_at": "<ISO8601>", "last_run_id": "evo-..."}}`. It only advances after an analysis run lands successfully, takes the snapshot time when the run started, serves only as the checkpoint trigger criterion, and plays no part in deduplication |
| `drafts/<id>/` | Staged SPEC drafts (proposal.md / design.md / tasks.md / specs/\<capability\>/spec.md / .spec.yaml). Once accepted, the whole directory is moved out to `spec/changes/<evo-*>/` (committed and registered in STATE); when rejected, the whole directory is deleted; a `draft_failed` draft is deleted as soon as lint fails |
| `out-<run_id>.json` | The analysis run's contract artifact (`items[]` with verdicts and draft text), deleted by the framework as soon as it has been read and landed (handled the same way as `self_review_out-*.json`) |

The drafts of accepted entries are **moved out of the staging area** and handed to `spec/changes/` (SPEC names uniformly take the `evo-` prefix). The draft staging area only keeps undecided entries; `evo-*` SPECs already registered under `spec/changes/` go through the existing pipeline (see [Lifecycle](../getting-started/03-lifecycle.md)) and are no longer associated with `.fenix/evolution/`.

## .fenix/spec-review/ review run artifacts

The review run artifacts of the plan review gate (see [Governance rules](../guides/07-governance-safeguards.md#spec-proposal-review-gate)) land in `.fenix/spec-review/<spec>/`:

| File | Semantics |
|------|------|
| `.fenix-run-result.json` | Review result contract: `status` (`approved` / `repaired` / `rejected`) + `findings[]` (each with aspect / detail / evidence; `rejected` always carries `blocking`) + `repairs[]` (the reviewer's in-place repair list) + `confidence` |
| `snapshot.json` | Write-boundary snapshot taken before the review is dispatched (SPEC directory file hashes + workspace dirty-file hashes), used for out-of-bounds detection after wrap-up |

Review run_ids carry the `spec-review-` prefix, and their flow is recorded in `.fenix/runs/spec-review-<spec>-<timestamp>.jsonl`. For recovery from review-related freezes (`frozen: true`, with a `spec-review-rejected:` / `spec-review-incomplete:` marker embedded in error) see [Lifecycle](../getting-started/03-lifecycle.md#the-two-meanings-of-blocked); for the re-review entry point of non-frozen historical review blocked entries see [Governance rules](../guides/07-governance-safeguards.md#spec-proposal-review-gate).

## .fenix/regression/ full regression artifacts

Runtime artifacts of the full regression lane (for the execution declaration see [Configuration reference](09-config.md#regression-section-of-verifyyaml-full-regression-execution-declaration)):

| File | Semantics |
|------|------|
| `last-run.json` | Snapshot of the latest regression result (**a single overwriting snapshot**, no history of multiple rounds): `status` (`passed` / `failed` / `timeout` / `parse_error` / `never_run`) + `cmd` / `output` / `started_at` / `finished_at` / `duration_seconds` / counts (total/passed/failed/errors/skipped) + `failures[]` (name/file/line/time/kind/message) + `long_tests[]` (name/file/line/time) + `long_test_threshold_seconds` + `reason` (non-empty for timeout/parse_error) |
| `state.json` | Periodic scheduling dedup state: `last_run_date` (same-calendar-day dedup; **independent of** the self-review/code-review dedup state files) |
| `.running` | Running marker (started_at + timeout_seconds, used by the 409 single-flight guard of `POST /api/regression/run` and for the facet's `running` field; past its window it is treated as crash residue and considered not running) |
| `junit.xml` and the like | The JUnit XML produced by `regression.cmd` (path declared by `regression.output`, varying per project) |

The signal file `.fenix/regression_request.json` (manual trigger; written atomically by the dashboard → consumed by the daemon main loop, same signal family as code-review) is cleared as soon as it is consumed.

## Where to look when something goes wrong

| Symptom | Where to look |
|------|--------|
| SPEC status/priority | The spec's entry in `.fenix/STATE.md` |
| SPEC stuck in ready and not dispatched | The dispatch records in `.fenix/logs/fenix-harness.log` |
| Implementation progress | The tail events of `.fenix/runs/impl-<spec>-*.jsonl` |
| SPEC stuck in reviewing | The tail events of `.fenix/runs/spec-review-<spec>-*.jsonl` + `.fenix/spec-review/<spec>/.fenix-run-result.json` (the review result contract); if still under review, check whether the review run is running |
| SPEC blocked because of a review | The spec's entry in `.fenix/STATE.md` with `frozen: true` + the error field (an embedded `spec-review-rejected:` needs a human to rule on the plan; `spec-review-incomplete:` means you need to see why the reviewer did not complete; full format `用户指令冻结：原状态 reviewing · …`), see [Lifecycle](../getting-started/03-lifecycle.md#the-two-meanings-of-blocked) |
| Verification results | `.fenix/verify-progress/<spec>/report.json` + verification-report.md |
| Scenario failure screenshots | `.fenix/verify-progress/<spec>/screenshots/` |
| Alerts and automatic dispositions | `.fenix/admin_alerts.json` |
| Hook triggers and execution results | `.fenix/hook_audit.jsonl` (spec/event/action/status/duration, newest at the tail) |
| Administrator timeline | The Dashboard "Ops records" page / disposition records in admin_alerts.json |
| daemon log | `.fenix/logs/fenix-harness.log` |
| Project event timeline | `.fenix/PROJECT_LOG.md` |
| Daily todo/self-review | `.fenix/todo.md` |
| Improvement candidates / self-evolution drafts | `.fenix/evolution/items.jsonl` + `drafts/<id>/` (the "Self-Evolution" tab of the Dashboard Settings page) |
| Task progress | The checkbox state in `spec/changes/<spec>/tasks.md` |
| Full regression results | `.fenix/regression/last-run.json` (the "Test regression" facet of the Dashboard project page); periodic dedup is in `last_run_date` of `state.json`, the manual trigger signal is `.fenix/regression_request.json`, and the running marker is `.running` |
| Which quality gate it is stuck at | `.fenix/verify-progress/<spec>/quality-gates.json` (three persisted items; the other three are synthesized by the framework) + the gate card on the Dashboard detail page |
| Whether fastlane was adopted | `.fenix/verify-progress/<spec>/fastlane_decision.json` (admission/fallback decision and rationale) |
| code-fix ledger and fix progress | `.fenix/code-review/items.jsonl` (the ledger) + `fix-progress.json` (batch progress) + `fix-deferred.json` / `fix-failed.json` (defer and failure archives) |
| Whether self-healing restarts are looping on their own trigger | `.fenix/restart_history.jsonl` (the `self_triggered` / `self_triggered_streak` fields) |
| Whether the supervisor has circuit-broken | If `.fenix/supervisor_fused` exists, it has circuit-broken (it contains the failure count and pid); after fixing, delete the file and restart the supervisor; for the runtime self-report see `supervisor_runtime.json` |

## Related documents

- [Dashboard handbook](../guides/08-dashboard.md) — The same data in a graphical interface
- [Logging](11-logs.md) — Purpose, format, rotation, and archiving of each log file
- [Verification system](../guides/05-verification.md) — Verification artifact semantics
- [Troubleshooting](../runbooks/12-faq.md) — Fixes organized by symptom
