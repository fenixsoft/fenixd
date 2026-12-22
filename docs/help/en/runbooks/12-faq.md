# Troubleshooting

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This chapter organizes common Fenix problems as "symptom → cause → fix", covering the likely causes, the remedies, and the dedicated chapter where the details live. Every entry comes from a situation you can actually run into, and ends with cross-links to the relevant documents.

## 1. SPEC stuck in ready and not dispatched

**Symptom**: the SPEC status stays ready for a long time and no implementer run starts.

**Cause** (ordered by likelihood): higher-priority SPECs are occupying the concurrency quota (`agents.max_concurrent`; scheduling is strict-priority by default, and once `pm.dispatch.aging` is on, waiting SPECs are relaxed step by step so high priority no longer strictly monopolizes the concurrency slots); the daily run limit `agents.daily_run_limit` has been reached; the implementation attempt budget has been reached (the used count has hit the `agents.impl_run_budget` cap); the SPEC is in a dispatch-lock backoff period (`pm.dispatch_backoff_schedule`, with error recording backoff until); or the daemon is simply not running.

**Fix**: first confirm the daemon is healthy with `/fenix-status` and the Dashboard overview page; then check the implementation attempt budget usage in the Dashboard detail view and the spec's `error` in STATE.md. If the budget is confirmed exhausted, adjust `agents.impl_run_budget` after a human assessment (hot-reloads in about 30 seconds) and reset the spec.

**See also**: [Governance and safeguards](../guides/07-governance-safeguards.md#three-kinds-of-budget), [Lifecycle and state machine](../getting-started/03-lifecycle.md#blocked)

## 2. SPEC keeps getting sent back between ready and implementing

**Symptom**: the SPEC keeps bouncing between ready and implementing with no visible progress.

**Cause**: the run dies instantly after dispatch (fails right at startup), and after the cooldown it is re-dispatched immediately, forming an idle loop.

**Fix**: look at the first event of the latest impl run jsonl; the cause of an instant crash is usually an environment or command error; then check whether Admin Monitor has reported a `flapping` or `repeated_failures` signal; fix the root cause (such as a broken commands.test/build) and reset the spec.

## 3. Abnormal token consumption

**Symptom**: the Dashboard token panel climbs fast, or you receive an 80%/100% budget alert.

**Cause**: three common ones: verification scenarios fail repeatedly, so the repair loop runs several re-verification rounds; a stuck run idles through timeout supervision extensions; several fixes with the same root cause are dispatched in parallel.

**Fix**: first lower `agents.timeout_supervision.max_extensions` or set it to 0 to shrink the extension ceiling; then check whether you are in a repair loop by looking at the re-verification rounds and failure screenshots under `.fenix/verify-progress/<spec>/`; if you suspect a run is idling inefficiently, you can turn on `agents.run_stall_budget_*` (off by default), and a run that stays stalled throughout the observation window is actively terminated with a `[run-stall-budget]`-prefixed error instead of being dragged along by timeout extensions (see [Governance and safeguards](../guides/07-governance-safeguards.md#run-stop-loss-run-stall-budget)); for an emergency stop you can freeze the SPEC directly in the Dashboard. Note that a budget alert does not freeze the SPEC by itself; the handling is a human decision ([Configuration reference](../reference/09-config.md#agents)).

## 4. merge conflicts failing repeatedly

**Symptom**: the SPEC fails repeatedly at the merge-back stage and ends up blocked.

**Cause**: a git conflict with the main branch or another worktree; consecutive failures reach `merge_breaker_threshold` (default 2) and the circuit breaker trips.

**Fix**: clean up the git state as prompted (stash / branch conflicts), resolve the conflicts by hand, then reset the spec to merge again; also check the evidence of the `merge_streak` alert (critical level).

**See also**: [Governance and safeguards](../guides/07-governance-safeguards.md#merge-repair-channel-and-circuit-breaker)

## 5. Verification keeps failing and fixes do not work

**Symptom**: the verification report keeps failing and fix branches have been derived several layers deep (fix-fix-…).

**Cause**: either the root cause was not pinpointed (insufficient evidence in the verification report), or an environment problem is causing false failures.

**Fix**: rule out false failures first: a build failure or an unreachable application is not judged bug-found, so confirm it is not an environment problem before going further; then look at the failure screenshots in `.fenix/verify-progress/<spec>/screenshots/` and the assertion message in report.json to locate the root cause. The repair loop has a three-round circuit breaker; if `family_explosion` (the fix family tree exceeded its limit) has been triggered it goes to a human; at the same time, review the verify.yaml contract by hand (whether the BASE_URL rule is injected properly).

**See also**: [Verification system](../guides/05-verification.md), [Files and data map](../reference/10-artifacts.md)

## 6. Escalation alerts keep popping up

**Symptom**: the same SPEC keeps raising alerts in the banner at the top of the Dashboard.

**Cause**: within the `admin.escalation_cooldown_minutes` cooldown, repeated alerts are suppressed (for the default and how to tune it see the governance and safeguards chapter, linked in the fix below); frequent firing usually means the predicament is real and keeps recurring after being resolved automatically.

**Fix**: check the disposition records in admin_alerts.json to see what the automatic resolution was based on; then look up the rule for the signal type in the governance chapter ([Governance and safeguards](../guides/07-governance-safeguards.md)).

## 7. The daemon keeps restarting or has gaps

**Symptom**: SPEC progress goes backwards, and an interrupted state is rolled back to ready.

**Cause**: the daemon is hosted by the supervisor (`fenixd_supervisor.py`), so an abnormal exit is pulled back up automatically; after the restart, `implementing`/`testing` roll back to ready.

**Fix**: check the tail of the daemon log `.fenix/logs/fenix-harness.log` to confirm the crash cause; if needed, rebuild the environment with `/fenix-setup`, or manage several projects in one place with `/fenix-dashboard`. Restart recovery is designed behavior ([03 Lifecycle](../getting-started/03-lifecycle.md#daemon-restart-recovery)), not data loss.

## 8. restart_request never takes effect (project shows as unmanaged)

**Symptom**: the daemon process is running, but after `touch .fenix/restart_request` the daemon does not restart and the restart_request file stays behind; the project card on the Dashboard overview page shows "Running · unmanaged"; approval pushes get no response either.

**Cause**: the project is in the `unmanaged` hosting state: there is a daemon process but no supervisor (`fenixd_supervisor.py`). The supervisor is the only consumer of restart_request, and a bare daemon does not check the file, so the request signal stays forever and locks out every later approval push for the project (the single slot is occupied). Typical scenarios: an existing project that never went through `/fenix-setup` hosting, or a supervisor that crashed and nobody restarted.

**Fix**: on the Dashboard project card, go to "More" → "Install hosting" to run "stop the bare daemon → start through the supervisor" in one click; or rerun `/fenix-setup`. Once hosting is installed, the supervisor sees and consumes the leftover restart_request as soon as it starts, the daemon picks up the new code, and the restart_failed alert can be closed.

**See also**: [Governance and safeguards](../guides/07-governance-safeguards.md#restart-protocol), [Dashboard handbook](../guides/08-dashboard.md#hosting-badges-and-install-hosting)

## 9. Manual takeover of a SPEC

**Symptom**: you want to pause the automation and handle things yourself, or let the Administrator step in.

**Fix**: freeze it with "Freeze" on the Dashboard SPEC row (the CLI has no freeze/unfreeze command; the Dashboard is the only entry point for both). The SPEC enters blocked with the frozen marker and the automatic chains all detach; when you are done, use "Unfreeze" on the Dashboard to restore the previous status. If you only want the Administrator to diagnose once, use "Call in Admin" on the SPEC row; it writes admin_invoke_request.json and the daemon invokes it on its next loop.

**See also**: [Lifecycle and state machine](../getting-started/03-lifecycle.md#freeze-and-unfreeze), [Dashboard handbook](../guides/08-dashboard.md)

## 10. A configuration change did not take effect

**Symptom**: you changed a key in `.fenix/config.yaml` but the behavior did not change.

**Cause**: you changed a key that needs a restart (see the table in [Configuration reference](../reference/09-config.md)); or both `agents.timeout_supervision` and the top-level `timeout_supervision` are configured (the top-level one is only a fallback switch); or you were misled by the differences between template values and code defaults ([Template values vs. code defaults](../reference/09-config.md#template-values-vs-code-defaults)).

**Fix**: decide whether to restart the daemon by the way of taking effect marked for the key; judge the effective value by the project config.yaml.

## 11. Locating files and directories

**Symptom**: while troubleshooting you need a certain artifact (report/log/screenshot) but cannot find it.

**Fix**: check item by item against [Files and data map](../reference/10-artifacts.md#where-to-look-when-something-goes-wrong). Files inside `.fenix/` can all be regenerated safely, and a missing file does not necessarily mean something is wrong.

## 12. A hook did not fire or you got a hook_failure alert

**Symptom**: a configured hook did not run after a SPEC status change; or a `hook_failure` alert appears on the Ops records page.

**Cause**: a failed hook action is neither retried nor deduplicated (git failure, webhook unreachable, shell non-zero exit/timeout), and every failure alerts directly. A hook not firing is usually due to: a manual edit of config.yaml that left out `id` (an entry without an id never runs and leaves no trace), an `events` spelling outside the 11 status enum (including the `all-done` pseudo-event), `enabled: false` (the audit records skipped), or the 30-second hot reload window not having elapsed since saving.

**Fix**: first look in `.fenix/hook_audit.jsonl` (or "Recent runs" in the Dashboard Hook tab) for records by spec: status=skipped means it was disabled; status=failure means the action errored, with detail holding an output summary; no record at all means it was not matched at the matching stage (check the id and events). After correcting the configuration it takes effect automatically through hot reload within ≤30 seconds. For the full key reference see [Configuration reference](../reference/09-config.md#hooks).

## 13. Agents still use the default gateway after configuring a Provider

**Symptom**: `agents.models` assigns a Provider to a role, but judging by the `model@provider` marker on the timeline or by the bill, requests still go to the default gateway such as cc-switch.

**Cause**: four common ones: the role key is wrong or is an unknown role key (unknown keys are skipped with a downgrade and an ERROR alert); the Provider name is misspelled (there is no such `name` in the `llm.providers` registry, so the candidate is skipped); every candidate on the candidate chain is in switch cooldown or circuit-broken (chain_exhausted; this dispatch fails outright without consuming a spec retry and recovers automatically after the cooldown window); or the 30-second hot reload window has not elapsed since the configuration was saved.

**Fix**: first look at the `model@provider` that actually drove the run on the SPEC detail timeline to confirm the channel; then compare `agents.models.<role>.provider` with `llm.providers[].name` character by character. Note that the agent channel is isolated from your user session ([LLM Provider isolation](../getting-started/02-concepts.md#llm-provider-isolation)): whether an agent uses the Provider is decided solely by the `agents.models` assignment, and changing your `~/.claude/settings.json` does not affect an agent that has been assigned.

## 14. The model chain contains a rejected model

**Symptom**: the log shows a WARNING that a model was rejected by the provider (naming the provider and model); or the spec error / a Dashboard alert says the whole model chain is unavailable (`[model-chain-unavailable]`), with the text naming the provider and model to remove.

**Cause**: the `agents.models.<role>.provider` candidate chain contains a model name the provider has explicitly rejected. This is a deterministic failure unrelated to gateway load; retrying, waiting, and re-dispatching will not heal it. The framework only does in-run failover along the chain (each rejected entry still makes that run waste one process start + one failure alert) and does **not** modify the configuration automatically; when there are no more candidates at the end of the chain, the run ends attributed to `[model-chain-unavailable]`, the dispatcher does not re-dispatch, does not increment retry, and does not flip the state machine, and the spec waits as-is for a human to remove the entry.

**Fix**: the model chain is defined in `agents.models` of the **runtime** `.fenix/config.yaml` (the template only has commented examples, no active chain). Remove the rejected entry by hand (no daemon restart needed; the chain is re-parsed on every dispatch): when several roles share the same entry, remove it at every reference; after removing, check that each chain still has ≥3 entries (if not, add other usable combinations first before removing). Then clear the spec's `error` field to trigger re-dispatch, and register a follow-up reminder in `.fenix/todo.md` so that the chain's depth shrinking does not go unnoticed weeks later. The conditions for restoring a removed entry (all must hold before adding it back): the provider side confirms support for the model name + a manual probe call succeeds without `unrecognized_model` + the first run after adding it back no longer shows the WARNING; a model name change (upgrading to a new version name) does not count as "the same model recovering" and is probed again as a new entry.

**See also**: [Configuration reference](../reference/09-config.md#agents)

## 15. Throughput and drain tuning

The three items below only change the runtime `.fenix/config.yaml`; they take effect through hot reload in about 30 seconds, with no daemon restart needed.

**To tune dispatch concurrency**: `agents.max_concurrent`, code default 5; when the key is absent the default applies. Before raising it, check two things: the free space on the disk holding `worktree.base_dir` (each concurrent implementation run gets its own worktree, roughly N × repo size) and the concurrency quota of the model gateway. When several runs reach the wrap-up regression checkpoint at the same time, the host-level full-suite.lock mutex serializes them, so raising concurrency only lengthens the lock queue and does not change the mutual exclusion. To roll back, restore the previous value or delete the key; in-flight runs are not affected.

**merge-back is intercepted and escalated**: before merge-back starts, it pre-checks "dirty WIP file set on the main tree ∩ files touched by the branch"; when the intersection is non-empty it does not start the merge and raises a human escalation alert (including the list of intersecting files and their sources on both sides). Fix: clean up the main-tree WIP by hand (`git add/commit` or `git stash push`) and the spec is re-dispatched from ready. The criterion is conservative (overlaps that different hunks could auto-merge are also intercepted); once you have confirmed there is no real conflict you can temporarily open the escape hatch `worktree.merge_precheck_bypass: true` to merge directly, and set it back to false when done. The policy key `worktree.mergeback_wip_overlap_policy`: default `escalate` (intercept and escalate to a human); `auto` keeps the old automatic stash semantics (overlapping changes are stashed and restored after the merge); `block` intercepts just like escalate.

**A planned restart kills in-flight runs outright / the drain is 0**: the drain window of a restart (triggered by `.fenix/restart_request`) is governed by `agents.run_drain_max_seconds` (code default 60 seconds) and must be ≤ `admin.shutdown_drain_seconds` (when shutdown>0; when both are explicitly configured and the rule is violated, configuration loading fails outright). The restart flow: stop new dispatch → broadcast a checkpoint flag once to every in-flight run (prompting the implementation side to persist and wrap up quickly) → wait at most the drain window → force-kill runs that exceed the window while preserving their branches for resumption (the drain set also covers registered lane processes such as ocr). The drain start and end can be seen in the planned restart / Drain finished records of the daemon log; if the log says the drain window is 0s, `run_drain_max_seconds` has been explicitly set to 0, which is a misconfiguration (in-flight work will be terminated without draining), and setting it back to a positive value fixes it. If the project has `admin.shutdown_drain_seconds: 0` configured, setting it to a positive value by hand restores draining first.

**See also**: [Configuration reference](../reference/09-config.md), [Governance and safeguards](../guides/07-governance-safeguards.md)

## 16. code-fix dispatches no batches or a periodic review run hangs

**Symptom**: a periodic review run does not wrap up for a long time (typical form: the network hangs during the ocr scan stage, with only tens of seconds of CPU over several hours); or the code-fix ledger does not get a new batch dispatched for a long time.

**Cause**: the two are independent of each other. The guard chain for code-fix batch dispatch (enabled / its own single-flight / no open entries / WIP pre-check / regression contract) does **not** include "a review run is in flight": an in-flight review does not block batch dispatch, which is a structural decoupling convention (code-fix batch dispatch does not depend on whether a review run is in flight); the most common reason no batch is dispatched is simply that the ledger has no open entries (the checkpoint idles honestly) or that the WIP/regression guard intercepted it. The problem on the review run side is that without an automatic collection mechanism, the upper bound on how long a hung run hogs the lane is unlimited, and its artifacts stay stuck in `out-<run_id>.jsonl` instead of entering the ledger.

**Fix**: when a review run looks hung, the admin monitor watchdog judges by the dual criteria "artifact mtime (including shards) + process CPU time": progress on either resets the timer, and when both stay still for `admin.review_stall_minutes` (default 30, positive integer) the run is cancelled automatically; after the run wraps up, the existing first-aid booking path automatically turns the stranded findings into proper ledger entries, and a `review_stall_watchdog` alert is left as a trace; a manual cancel triggers the same first-aid booking. The cost of a false kill by the watchdog = a re-review in the next round after first-aid booking (upsert is idempotent by fingerprint, and artifacts already fully persisted are not lost), so you only need to trigger the review once more by hand in the "Code review" facet of the project page; to tell a false kill, compare the mtime/cpu_seconds in the alert evidence with the actual values, and if the readings disagree with the facts, suspect the inspection granularity first before raising the threshold. Threshold trade-off: lowering it (say to 15) collects hung runs faster but raises the false-kill rate of normal runs waiting on slow IO or long network calls; raising it (say to 60) gets close to zero false kills, but the upper bound on lane hogging grows with it.

**See also**: [Logging](../reference/11-logs.md)

## Related documents

- [Core concepts and architecture](../getting-started/02-concepts.md), [Lifecycle and state machine](../getting-started/03-lifecycle.md)
- [Verification system](../guides/05-verification.md), [Governance and safeguards](../guides/07-governance-safeguards.md)
- [Configuration reference](../reference/09-config.md), [Files and data map](../reference/10-artifacts.md)
- [Upgrade and migration](19-upgrade-migration.md) — Version upgrade action sequences, data migration, and rollback
