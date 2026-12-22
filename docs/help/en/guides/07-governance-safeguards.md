# Governance and safeguards

> Last updated: 2026-12-21 ｜ Applies to: ≥ v0.2.31

This page walks through Fenix's safeguard mechanisms and scheduling governance rules. The safeguard section goes layer by layer through declaration lint, gates, and runtime guards, explaining what each one intercepts, what you see when it fires, and how to get out; the scheduling governance section gives the numeric values and configuration keys behind the budget, backoff, and circuit breaker rules.

## Safeguard mechanisms

The framework cannot run cleanly forever: a model may write a wrong file path, a verification scenario may be polluted by an environment problem, and an implementer agent may get stuck in pointless retries. Fenix therefore ships a defense-in-depth system; from the moment a SPEC is registered, every point where something can go wrong is covered by multiple layers. The inner layers intercept deterministic errors and the outer layers catch the unexpected. Declaration lint catches format and path errors before submission; the state machine transition gate and the artifact hard gate run deterministic checks at critical points; runtime guards intercept out-of-bounds operations in real time while an agent is running; the self-healing chain automatically restores a schedulable state after an abnormal interruption; and the alert system escalates to humans when self-healing cannot cover the case.

### Declaration lint: catching errors before they enter the pipeline

Before a SPEC is promoted from `drafted` to `ready`, the framework checks the deliverable declarations it wrote in the `## Deliverables` section of `tasks.md`. This gate exists to catch "the SPEC's own deliverable declarations are wrong"; code bugs are not its job. It looks for paths that use placeholders, `kind: modify` entries that point at a directory or a location that does not exist, or absolute paths outside the repository. If such errors were let through, the entire implementation run that follows would fail for nothing at wrap-up reconciliation and waste a round of agent run budget.

**What it catches**: declarations must satisfy the following deterministic rules, and the task grouping format in `tasks.md` is validated as well.

1. The path contains a `<` / `>` template placeholder; the guard silently skips such an entry, which makes it useless;
2. `kind: modify` points at a main-tree directory instead of a specific file; a directory cannot be reconciled file by file;
3. A path referenced by `kind: modify` or `kind: reference` does not exist in the main tree; modify edits an existing file and reference cites an existing file, so a missing path means the declaration is wrong;
4. `kind: new` hits exactly one file with the same name in the repository, which suggests a typo; zero hits or multiple hits are let through and left to later layers;
5. The path of `kind: modify` or `kind: new` is excluded by `.gitignore` and can never be delivered on any branch;
6. The resolved path falls outside the project root; paths outside the repository cannot be delivered.

These rules only catch deterministically invalid shapes; if the lint itself fails, everything is let through, so a broken checker never blocks the pipeline. The same pass also checks that task group titles follow the `## <number>. <title>` format (the dot after the number is optional, so `## 1 title` is also valid), otherwise the downstream task progress parser would drop them. Promotion also runs a softening pass first: a gitignored or out-of-repository path that was meant as a reference but written as `kind: new` / `kind: modify` is automatically downgraded to `kind: reference` and written to the audit log, which reduces false positives.

**What you see**: promotion is refused, the SPEC stays in `drafted`, and the error details are written to `STATE.md`; the Dashboard or CLI feedback tells you which declaration hit which rule. If a template placeholder is hit, promotion may not report an error at all and the problem only surfaces at the later wrap-up check.

**How to get out**: edit the `## Deliverables` section of `tasks.md` according to the error details, that is, replace directories with specific files, fix the path or `kind`, remove placeholders, then promote again.

The scenario authoring stage has its own write-to-disk guard: the first time verification scenarios are written, every scenario's steps and assertions must be empty arrays, that is, a bare skeleton. This forces the agent to lay down the skeleton first and fill it in batch by batch, which avoids writing the full set of content-bearing scenarios in one go and leaving the authoring progress bar stuck at 0% for a long time.

These errors are caught before any implementation run budget is spent. So when you see a SPEC sitting in `drafted` with a declaration error, fix the declaration first instead of clicking promote or retrying dispatch repeatedly. For the full rules and the softening sequence, see [Mechanized pre-constraints on deliverable declarations](spec/knowledge/domains/implementer-lane/declaration-premechanize.md) and [Deliverable declaration reconciliation and adjudication pipeline](spec/knowledge/domains/implementer-lane/deliverable-declaration-triage.md).

### Gates: deterministic checks at critical points

Declaration lint intercepts before submission; gates run structured checks at every critical point of the SPEC lifecycle. They do not rely on LLM judgment and only read whether the data structure is compliant. The gates cover these dimensions: the state machine transition gate controls the legality of state transitions, the artifact hard gate validates the classification and evidence completeness of verification reports, and the environment gate prevents misjudgment when the verification environment is abnormal.

#### State machine transition gate

Only legal transitions are allowed between the 11 SPEC states. An illegal transition, such as jumping straight from `done` back to `ready`, is rejected by the state machine, and `STATE.md` is never written into an inconsistent state.

Manual freezing also acts on the state machine: after you freeze a SPEC in the Dashboard or CLI, a freeze flag is written to its `STATE.md` entry, and from then on every automated path is blocked from rewriting that SPEC's state. While frozen it stays in `blocked`, takes no part in scheduling, and is not auto-recovered. Freezing supports unfreezing on a schedule: the `frozen_until` field lifts the freeze automatically when it expires.

As a result the state trajectory never shows jumps or contradictory states; the state you see in the Dashboard is exactly the state the scheduler honors.

#### Freezing stops in-flight agents

Freezing does more than block new dispatches; it also terminates the agents that are **already running** under that SPEC. That covers every role: review, implementation, verification, repair, and fast-track.

Here is how freeze, unfreeze, and delete treat in-flight runs.

| Aspect | Behavior |
|------|------|
| Frozen label on the list page | The SPEC is in `blocked` with a freeze flag; in-flight runs wrap up as "terminated by freeze" within about 10 seconds at most and leave a final-state line in the run artifacts |
| How the framework terminates an in-flight run | It first takes a WIP checkpoint of the current worktree to preserve the uncommitted state, then terminates the process; if the process is still alive after the grace period (10 seconds at most), it is killed. A run terminated by freeze is not retried, not redispatched, and does not flip state; the branch and the implementation run record are kept, and a separate freeze-hold flag is written (it is neither read nor written by cancel-hold) |
| How work resumes after unfreeze | If, at unfreeze time, the retained branch has commits not yet merged into main, work resumes automatically on that branch; with no branch, zero commits, or an unavailable carrier, it goes through a normal redispatch (from scratch) and leaves a WARNING record |
| Delete stops first, then deletes | Before deleting (soft-deleting) a SPEC, the framework first terminates every in-flight run under it and waits for the final state, and only then moves the directory and removes the STATE entry; if the wait times out, it returns a failure and never leaves a half-deleted state. When the daemon is not hosted by the supervisor, a delete request for a SPEC with in-flight runs is refused |

The "resume run" entry point for the cancel-hold state is described in [Lifecycle](../getting-started/03-lifecycle.md).

After you click freeze you no longer have to wait for a run to finish on its own, and you do not have to worry about it keeping on editing files; unfreezing does not start from zero, and if the retained branch has commits the work continues from there. For details see [Freeze stops in-flight agents](spec/knowledge/domains/project-management/freeze-stop-inflight-agents.md) and [Delete stops in-flight agents](spec/knowledge/domains/project-management/delete-stop-inflight-agents.md).

#### Artifact hard gate

Once a verification run completes, planner-judge adds a classification and evidence for every scenario that did not pass, and the framework then runs a hard check on the enriched report.

**What it catches**:

- Every scenario that did not pass must carry one of the four valid classifications: `product-bug` / `test-defect` / `flaky` / `env`;
- Every scenario that did not pass must come with evidence, which can be a list of failed assertions, a screenshot path, or the first failed step;
- Each failed assertion must be classified individually with non-empty evidence, and the number of attribution entries must equal the number of failed assertions, so that a product bug cannot drown in a blanket exemption;
- A scenario classified as `product-bug` / `test-defect` must have the state `failed`; otherwise it is forcibly rewritten and the report is annotated "corrected", because the model's self-reported state value is not trusted;
- Whitewashing check: a report that declares `verified` although every scenario failed (0 passes), or that lets `env`-classified failures through directly as an exemption, is rejected;
- A fast-track result must be structurally complete, that is, the scenario, result, and verdict fields are all present; every scenario must have been executed, with the designed set and the executed set matching word for word to prevent silent omissions; every scenario that did not pass must carry a classification and evidence;
- Read-side gate: a verdict that is outside the allowed set or cannot be parsed is treated as a failure and is never used to advance state; the same applies on the verification report write-back side, where an empty report is never written when structured data is unavailable and state advancement is blocked outright.

Verdict attribution is computed on the framework side by evidence level: an attribution backed by an algorithmic tag, or by a screenshot plus a failed assertion, counts as evidence-backed; one that involves a visual symptom but has no screenshot counts as awaiting visual evidence; everything else counts as speculation. If every scenario being sent back is at the speculation level, the framework suppresses the bug-found send-back and would rather trigger a re-verification or write an error for human review. Multiple scenarios sharing exactly the same hard-coded attribution text are also caught by a duplicate check.

**What you see**: the report is rejected or scenarios are mechanically rewritten, and the round cannot reach `verified`; when the read side receives an unparseable verdict, the SPEC is blocked and a critical alert is left behind, so it neither fails silently nor passes silently.

**How to get out**: fix the report errors by adding classifications, adding evidence, or re-running verification; if the model misjudged the state, treat the mechanically rewritten `failed` as the truth and fix from there.

A report that is "all green" but carries a non-compliant classification or evidence is not accepted as a pass. So if a SPEC is stuck at a report validation stage, look at the classification and evidence gaps in the report first, then decide whether to fix the report or fix the product. For feature and check details see [Verdict result integrity](spec/knowledge/domains/verdict-adjudication/verdict-result-integrity.md), [Verdict evidence taxonomy](spec/knowledge/domains/verdict-adjudication/verdict-evidence-taxonomy.md), [Verification report persisted on write](spec/knowledge/domains/verify-pipeline/verification-report.md), and [Error attribution denoising and evidence reading](spec/knowledge/domains/run-resilience/error-attribution-denoise.md).

#### Environment gate

A failing verification scenario is not always a product bug. A mock step cutting the event stream so the page DOM never updates, the instance under test going unreachable, or a client-rendered app showing a blank screen on cold start can all make a scenario fail. If such failures were treated as product bugs, they would trigger unnecessary fix sub-SPECs and burn implementation budget for nothing.

**What it catches**: after scenario settlement, the framework inspects the step sequence and environment probes of failed scenarios. If the failure is a pure wait timeout and the probe confirms the instance is unreachable, or the client first-frame evidence shows a blank screen, the scenario is downgraded to `blocked-env` instead of an ordinary failure.

**What you see**: the scenario state shows `blocked-env`, the SPEC detail page is marked as environment-blocked, and the case is escalated for human review; these scenarios do not enter the product attribution pipeline and never trigger fix sub-SPECs.

**How to get out**: fix the verification environment and re-run verification, or follow [Manual adjudication when all verification failures are attributed to the environment](#manual-adjudication-when-all-verification-failures-are-attributed-to-the-environment) to grant the environment exemption and move on.

Environment problems are neither misjudged as product bugs nor allowed to hide real rendering problems behind a simple pass. So when you see `blocked-env`, check the environment first instead of rushing to redispatch implementation. For details see [Verification environment gate](spec/knowledge/domains/verify-pipeline/verify-environment-sanity-gate.md) and [Verdict env exemption and the admin escalation handshake](spec/knowledge/domains/verdict-adjudication/verdict-env-exemption-handshake.md).

### Runtime guards: real-time interception while agents run

Gates intercept at critical points such as state transitions; runtime guards keep watch for the whole time an agent is running. A guard either intercepts in real time at tool calls or runs a wrap-up reconciliation at the pipeline level.

#### Real-time interception at tool calls

Real-time interception at tool calls includes the following guards.

| Guard | What it catches |
|------|------|
| worktree isolation | When an agent runs inside a worktree, file-writing tools are refused if they point at the main tree instead of the worktree, and the corrective hint gives the relative path inside the worktree; path traversal that escapes the worktree with `..` is intercepted as well |
| Image read guard | When the model does not support image input, it stops the verifier / planner from reading PNG/JPG files, which keeps screenshots out of the conversation where they would fail the request and waste the whole round |
| Scenario batching guard | The bare-skeleton write guard from the scenario authoring stage described above |

These guards are independent of one another; when any one of them fires, the others behave exactly as before.

You do not need to check after every round whether the main tree got dirtied; a blocked write raises an explicit error in that round instead of turning into an accident you discover later. For details see [Workspace isolation](spec/knowledge/domains/worktree-vc/worktree-isolation.md).

#### Wrap-up guards: the final reconciliation before declaring completion

After an implementer agent finishes writing code and before it submits, the wrap-up guards mechanically check the following items.

| Guard | What it checks |
|------|------|
| Zero-change guard | Checks whether the run produced any new commit; a run that claims success but has neither a new commit nor any edit/write-file calls is marked failed and redispatched |
| Deliverable guard | Extracts the Deliverables declarations from `tasks.md` and checks one by one whether each declared path really exists on the branch; a missing item blocks wrap-up, and the adjudication details for missing items are in [Deliverable declaration reconciliation and adjudication pipeline](spec/knowledge/domains/implementer-lane/deliverable-declaration-triage.md) |
| Repair round budget | The same failure chain gets at most 2 repair rounds; beyond that it falls back to the normal redispatch channel |
| fast-track hard check | A bug-found verdict automatically escalates to full mode to continue the repair |
| Implementation attempt budget | The number of implementation run starts is additionally bounded by `agents.impl_run_budget`; once exhausted the SPEC goes to `blocked` for a human |

All of these reconciliations are deterministic, mechanical checks that do not rely on LLM judgment.

Empty runs, missing deliverables, and endless repairs never slip through; when you see a SPEC on the list page bouncing back to implementation again and again or going to `blocked`, the missing-item list or budget-exhausted hint in the error tells you which guard is at work. For details see [Implementer deliverable gate](spec/knowledge/domains/implementer-lane/implementer-deliverable-gate.md).

#### Where declaration path corrections are written back

When a judge rules on a correction such as "the declared path is a typo; the actual path is X", the write-back target is decided by **the layer where the effective declaration was hit**, and is not fixed to the main tree: if the declaration takes effect inside a worktree, the correction is written to that worktree and committed with the branch; if a main-tree declaration was hit, the main tree is written; if the declaration exists only in a read-only layer, it is settled through the dispute audit. After the correction lands, the guard re-reads it with the worktree > branch > main precedence; if the old path is still read back, the correction is judged ineffective. Repeated errors on the same path trigger a separate circuit breaker counter, which keeps correction loops from spinning.

After the framework corrects a declaration you do not need to edit the main tree by hand; if the same path keeps erroring, the correction was not written back to the layer where it takes effect, and the framework stops and hands over to a human instead of redispatching forever. For details see [Declaration correction write-back layer contract](spec/knowledge/domains/implementer-lane/relocation-writeback-layer.md).

### Self-healing chain: automatic recovery after abnormal interruptions

Even with lint, gates, and guards in place, the runtime still sees agent crashes, abnormal daemon exits, leftover worktrees, and the like. The self-healing chain aims to repair these automatically back to a schedulable state without losing state or wasting money.

#### Boot recovery: rolling state back after a daemon restart

The daemon is hosted by the supervisor, which brings it back up automatically after an abnormal exit. On restart the framework rolls every SPEC that was interrupted in `implementing` / `testing` back to `ready`, clears the stale run fields, resets the retry counters, and puts them back into the scheduling pool. This rollback is designed behavior, not data loss: a SPEC in an interrupted state has no completed run anyway, and staying in `implementing` would only deadlock the scheduler. Existing SPECs sitting in `drafted` are also promoted automatically during the fallback scan, provided `promote_mode` is `auto`.

After a daemon restart you do not need to put the SPECs stuck in interrupted states back into the queue by hand; they are rediscovered and dispatched. For details see the [Recovery continuity domain](spec/knowledge/domains/recovery-continuity/_domain.md).

#### Recovery follow-up review

Every automatic recovery registers an observation item, and after a configurable review interval the framework checks whether the SPEC really resumed making progress. If the review finds it still stalled, it reports a dispatch-stalled signal.

Automatic recovery is not the end of the story; if the SPEC recovers but gets stuck somewhere else, it escalates again as a stall alert, and you can step in on that basis. For details see [Post-recovery patrol](spec/knowledge/domains/recovery-continuity/post-recovery-patrol.md).

#### Run sweeper: cleaning up dangling runs

The runtime sweeper periodically checks run states in the `.fenix/runs/` directory: a run whose process has exited but whose state still shows "running" is marked as terminated by timeout and its scheduling lock is released, so run state left behind by a crashed agent process cannot deadlock the whole scheduling loop.

A process crash never leaves a SPEC permanently holding a concurrency slot. For details see [Runtime run sweep](spec/knowledge/domains/run-resilience/runtime-run-sweep.md).

#### Worktree leftover cleanup and autostash recycling

Every implementation run's worktree is registered in the active set when created and enters a grace period once the run ends; during the grace period it is kept for reference, and after it expires the sweeper recycles it. If the main tree has unstaged changes before a dispatch, the framework stashes them automatically (autostash) so that worktree creation and branch operations stay atomic. Stranded autostash entries are recycled as a fallback by a timed recycler: it first tries to merge them back into the main tree; if a conflict occurs, each file is handled under the triage rules below, and nothing is ever silently discarded.

Worktrees and stashes left by abnormal interruptions do not pile up forever, and automatic recycling never eats your uncommitted changes. For details see [Main tree WIP sweep](spec/knowledge/domains/worktree-vc/maintree-stray-wip-sweep.md).

#### Three-way triage for stash pop conflicts

The `git stash pop` of an autostash entry can also hit a conflict. The framework handles each conflict according to the situation on hand and **never discards any stash entry** along the way:

1. **Three-way retry**: it runs a three-way merge with the stash's parent commit, the HEAD at recovery time, and the stash contents; if that merges cleanly, the contents are restored directly;
2. **Recovery commit of only the conflicted paths**: it retrieves the stash side, then commits only the paths involved in this conflict, leaving an auditable disposition record;
3. **Fallback to the working tree**: at the very least it drops the full stash contents back into the working tree and records the disposition; it never force-overwrites or silently discards.

Stash entries are always kept on the books and never dropped automatically; you can recover them with `git show <sha>:<file>`. If conflicts remain after triage, the main tree stays in a half-merged state for a human to resolve. The recycler only runs when the scheduler is idle and never competes with normal dispatch.

Auto-stash and recycling never lose the changes in your main tree; if you find the main tree sitting in a half-merged conflict state, it means a human needs to resolve the conflict. For details see [stash pop conflict treatment](spec/knowledge/domains/worktree-vc/stashpop-conflict-treatment.md).

#### Checking the SPEC directory for uncommitted changes before merge

Merging the implementation branch back into the main tree (merge-back) has a pre-check. If the `spec/changes/<spec>/` directory has uncommitted edits in the main tree, untracked files included, some other session is editing that SPEC's task sheet or design document; merging at that point would stir the "document changes" and the "code changes" into the same commit.

The guard's response is a **bounded deferral**: by default one round every 60 seconds, at most 3 rounds, about 3 minutes in total, tunable through `mergeback.spec_dir_inflight_retry_delay_seconds` and `spec_dir_inflight_max_rounds`. During the deferral no implementation round is redispatched and no budget is consumed; once the limit is exceeded it falls back to the human channel and raises a merge circuit breaker alert. If the guard itself fails to parse, it lets the merge through, so a broken guard never blocks a normal merge.

When you edit the same SPEC document in the main tree, the background merge waits a while first instead of mixing the two sets of changes; if the wait limit is exceeded you get an alert to merge by hand. For details see [merge-back to the main tree](spec/knowledge/domains/worktree-vc/merge-back.md).

#### Restart protocol

The only supported way to start the daemon is through supervisor hosting: step 7 of `/fenix-setup` and the "Start" button on the Dashboard project page bring up the supervisor through a systemd service named after the project, generating and enabling the service if it is missing, and the supervisor then starts the daemon. systemd supervises the supervisor: it restarts the supervisor automatically after a crash, does not restart it when the circuit breaker has tripped or care has been given up, and starts it on boot. To stop, the framework writes `.fenix/stop` first and then sends the daemon a termination signal; the supervisor exits afterwards.

The daemon's run state has three values: `managed` means hosted; `unmanaged` means a bare daemon, with the process running but no supervisor, so nobody consumes restart requests; `stopped` means not running. When the daemon's startup self-check finds it unhosted, it raises an alert and escalates to a human. Starting and stopping a project is done through `/fenix-dashboard` or `/fenix-setup`.

When the Dashboard project page shows `unmanaged`, automatic recovery and self-healing restarts do not take effect; restore hosting through "Install hosting" in the Dashboard or via `/fenix-setup`. For details see [supervisor hosting](spec/knowledge/domains/daemon-runtime/supervisor-hosting.md).

#### Stale code self-healing and the startup failure circuit breaker

The daemon process holds the copy of the code that existed when it started, so in self-development scenarios "stale code" is the norm rather than an anomaly. Every 30 seconds the framework checks whether code files have new changes; once a change is detected it keeps marking the code as stale and raises a `stale_code` warning alert, which is not cleared until a restart refreshes the code or the on-disk code is rolled back. As soon as this alert is written it is automatically marked handled: it does not enter the human alert banner or the pending queue and is visible only on the ops log page and in the history section.

Stale code self-healing fires only when all of these hold: staleness is detected, `stale_code_selfheal.enabled` is true (it is on by default), the project is hosted by the supervisor, and there is no pending restart request to consume. The idle check requires all three sources to be empty: no active planner / implementer / verifier / judge runs; no in-flight agent run, spec-review reviews included; and no in-progress task in the admin disposition pool. After `stale_code_selfheal.idle_confirm_seconds` (600s by default) of continuous idleness, the daemon writes a restart request and the supervisor performs a graceful restart. Unhosted projects, that is `unmanaged`, do not self-heal: even if a restart request is written nobody consumes it, the stale alert simply stays, and nothing happens until you install hosting.

An automatic restart can bring in new code that fails to start: if the daemon exits within 60 seconds of starting, that counts as one startup failure, and after 3 consecutive failures automatic restarts stop, the circuit breaker flag `.fenix/supervisor_fused` is written, and a critical alert is raised. The manual recovery path is: fix the code → delete `.fenix/supervisor_fused` → restart the supervisor; or restart the supervisor process directly, in which case the counter and the breaker are not inherited by the new process. A daemon that survives longer than 60 seconds resets the consecutive failure counter. Turning `stale_code_selfheal.enabled: false` is another way out: the stale state and the alert are still produced, but restarts are no longer triggered automatically.

When you develop Fenix itself, you do not need to restart the daemon by hand after changing code; it schedules its own restart when idle. If the new code will not start, 3 consecutive failures trip the breaker and raise an alert; clear the breaker flag following the path above to recover. For details see [Stale code self-heal](spec/knowledge/domains/self-evolution/stale-code-selfheal.md).

#### Restart cooldown and self-trigger detection

Self-healing restarts can themselves create a positive feedback loop: after a restart the new process soon judges the code stale again and restarts once more. Every self-healing restart is therefore appended to `.fenix/restart_history.jsonl` (entries older than 24 hours are cleaned up at the detection point), and before firing, the framework applies a cooldown and then self-trigger detection.

First the cooldown. When the number of self-healing restarts within the `cooldown_window_seconds` window (1800s by default) reaches `cooldown_threshold` (3 by default), **or** the cooldown latch has not expired yet, the trigger is skipped and the idle timer is reset; the latch lasts `cooldown_duration_seconds` (600s by default) counted from the first entry into cooldown, and it guarantees that no restart fires before the cooldown ends. Entering cooldown for the first time raises a warning alert; during the cooldown the stale alert stays visible, it just no longer triggers a restart.

Then self-trigger detection. When staleness reappears less than `self_triggered_window_seconds` (300s by default) after the previous self-healing restart, it is judged self-triggered staleness: only a WARNING is logged, no restart request is written, and the regular cycle takes care of it once the window expires. Consecutive self-trigger counts accumulate per "restart cycle", and the one that reaches `self_triggered_threshold` (3 by default) is escalated to a critical alert, leaving a human to judge whether an evo run or a code update has created a loop.

Cooldown and self-trigger detection have **no independent switch**: the only way to turn them off is `stale_code_selfheal.enabled: false` as a whole, and with the default value the behavior stays as described. The related keys are configured in `.fenix/config.yaml` and take effect through the 30-second hot reload; the defaults are 1800 / 3 / 600 / 300 / 3 in that order, non-positive integers fall back to the defaults, and `0` does not act as off; they are not exposed in the Dashboard panel, see the [configuration reference](../reference/09-config.md#stale_code_selfheal-stale-code-self-healing).

If the same code keeps triggering restarts, the cooldown and self-trigger detection brake automatically, so in-flight reviews or implementations are not killed over and over; when you see the critical alert for a self-triggered loop, check whether an evo run is modifying its own code and creating the loop. For details see [Self-heal restart cooldown](spec/knowledge/domains/self-evolution/stale-selfheal-cooldown.md).

#### Hard cap on stale dangling timeout

Stale code self-healing waits as long as the system is "not idle". If the code is stale but no idle window ever arrives (dangling) for longer than `stale_code_selfheal.max_dangling_seconds` (14400 seconds, that is 4 hours, by default; `0` turns this off), the framework stops waiting for full idleness and goes straight to a planned restart. When the timeout fires it raises a warning alert that enters the human pending view, deduplicated every 60 minutes, with the message "self-healing was suppressed by a prolonged non-idle state; a forced restart has been performed".

When runs are going for a long time, code updates still take effect after 4 hours through the planned restart, and a pending alert explains why the in-flight tasks had to be interrupted.

### Alert system: escalating to humans when self-healing cannot cover it

The mechanisms above cover most abnormalities, but some situations cannot be handled automatically: the root cause of a merge conflict is divergent git history, a SPEC is stuck in `blocked` and automatic recovery does not help, or the same SPEC keeps failing for a different reason each time. The alert system is the channel that escalates problems the framework cannot solve to a human.

#### Alert detection

The daemon patrol runs once per scheduling cycle and detects several kinds of distress signals, each with its own detection logic and threshold. `repeated_failures` means the same SPEC keeps failing, `flapping` means the state machine is spinning in the `ready` ↔ `implementing` loop, `stuck` means a run is hung, `merge_streak` means merges keep failing, `blocked_stuck` means the SPEC lingers in `blocked`, `daemon_errors` means the daemon hit an error, `family_explosion` means the fix family exploded, `dispatch_stalled` means dispatch has stalled, and so on.

These signals are the main source of the alerts you see on the ops log page and in the red alert banner; each signal has its own threshold and disposition path, and not every alert points at the same problem.

#### Severity routing and cooldown

Distress signals are routed by severity: `critical` and `major` summon the Administrator, while `minor` and `auto-resolve` go to automatic resolution. Summoning the Administrator has a cooldown: within the cooldown period the same signal is only logged and does not summon again, which prevents the alert storm that repeated triggers would cause. The cooldown is configured with `admin.escalation_cooldown_minutes`; for the default value see [Alert severity routing](#alert-severity-routing).

The same problem does not spin up expensive disposition sessions again and again within a short time; seeing an alert does not mean the background is burning money on repeat.

#### Alert lifecycle closure

After an alert is raised, state changes of the linked SPEC are written back to the alert automatically and it is marked as auto-closed; these changes include recovering or passing verification, reaching the `done` / `pushed` final states, or leaving `blocked`. When an alert is written its structured trigger condition is recorded too, so the closure decision rests on explicit evidence rather than guesswork.

Regular escalation alerts appear in the red Dashboard banner, and environment-blocked alerts are marked `blocked-env` on the SPEC detail page. All of these alerts end up in `admin_alerts.json` and are shown together on the ops log page; each alert carries the signal type and severity along with evidence, a suggested action, and options, so you can rule on it as soon as you open it instead of waiting for a background investigation report; past investigation reports can still be viewed inside the alert entry.

Once the SPEC is fixed and leaves the blocked state, the old alert closes automatically and you do not need to clear it by hand; if you still want the history, go to the ops log page. For details see [Alert lifecycle](spec/knowledge/domains/admin-ops/alert-lifecycle.md) and [Human escalation alerts](spec/knowledge/domains/admin-ops/human-escalation-alerts.md).

#### Pre-probing request-type signals and disposition writeback

Request-type distress signals, that is `verify_regression_missing` / `verify_contract_missing` / `build_artifact_paths_missing`, run a **read-only pre-probe** at ingestion: if the request is already satisfied, for example because `verify.yaml` has in fact been added, the signal is marked handled right away with an audit trail and the Administrator is not summoned. Otherwise, once the admin disposition reaches a final state after summoning, the result is written back to the signal; manual triggers and exemption paths leave a trail as well, forming the "signal → disposition → writeback" loop.

After you add `verify.yaml` or the regression scenario, you do not need to wait for the Administrator to be summoned; a problem that is already solved no longer produces new alerts. For details see [Pre-probing request-type signals and disposition writeback](spec/knowledge/domains/admin-ops/signal-preprobe-handled-writeback.md).

#### Alert noise reduction governance

`daemon_errors` alerts have fingerprint-level noise reduction: the first scan after a daemon restart cools existing fingerprints down for 30 minutes, which avoids "re-announcing every old error on each restart"; duplicate entries with the same fingerprint are merged into a count. Project-level suppression shows up in two places: fixture projects with `fixture: true` in `dashboard.yaml` do not raise alerts for their errors, and "SPEC delivered but declared content missing" only sends a reminder and does not freeze the SPEC; artifact drift after delivery is a reminder, not an incident.

Sporadic daemon errors do not flood the screen on every restart, and content drift on a delivered SPEC does not suddenly freeze your project. For details see [Abnormal state detection criteria](spec/knowledge/domains/admin-ops/admin-monitor.md) and [Alert denoising and attribution forensics](spec/knowledge/domains/run-resilience/error-attribution-denoise.md).

### Ledger admission: which review findings enter the ledger

Not every finding produced by code review enters the ledger. The admission rule keeps only a bounded defect set: findings rated `critical` or `major` are always admitted; `minor` findings are admitted only when their category is `correctness` or `security`; `info` and other judgement-class findings (style, naming, consistency, maintainability, and so on) are dropped at the ingest entry. Regression-sourced entries (categories with the `regression-` prefix) are exempt from this rule and keep the existing same-day re-fix channel.

The admission setting lives in the "Ledger admission" dropdown of the "Code quality" card on the "Quality" tab of the Settings page, defaulting to "Defects only (defect)"; "Everything (all)" restores the legacy admit-everything behavior as a rollback channel. Invalid values fall back to the default and leave one warning log.

Drops are counted: after each review round's ledger ingest, the added, merged-as-similar, and dropped counts appear in the "Last ingest" line of the "Code review" facet on the project page. In the normal state the drop count stays near zero; a persistently high count means the reviewer's reporting criteria have drifted and deserve a look. This divides labor cleanly with the fix-cadence gate (severity-based deferral) of "Auto-fix code issues": admission decides what enters the ledger, the gate decides which ledger entries get fixed the same day, and the two do not interact.

For details see [Review ledger admission](spec/knowledge/domains/code-review-lane/review-ledger-admission.md).

### Review stopping before all shards are dispatched: early-exit detection and immediate takeover

A full-repository review lets the review agent split the work into batches and fan out subagents. Occasionally the agent stops working before every shard is dispatched: progress freezes halfway, the coverage numbers on the quality tab fall short, the run ends as `partial`, and a coverage-gap alert appears. The framework has a dedicated mechanical detection for this pattern plus minute-level remediation, so a manual full re-run is never needed.

**How the framework detects it**: before dispatching batches, the review declares a batch plan; at wrap-up the framework reconciles the plan against actual product coverage, and a batch with zero result rows is recorded as a missing batch. When missing batches exist and the run itself finished cleanly (no rate-limit stop-loss, no error, no timeout, and not a drain shutdown), the framework marks the run as an early exit, meaning the review stopped before finishing its shards. The check reads only the framework's own reconciliation result and never parses the wording of the review's reply, so rate-limited, timed-out, and other environment-driven endings are not misclassified.

**Immediate takeover in the same iteration**: once an early exit is detected, the framework does not wait for the next patrol tick (5 minutes by default); it dispatches a resume review within the same processing flow. The resume run covers only the remaining files and reuses the undispatched batch plan the main run already wrote, with no re-planning; the target is a resume dispatch within one minute of the main run finishing. All existing guards stay in force: the night quiet window, the single-flight check, the resume-attempt cap, and rate-limit attribution can each turn the takeover down, in which case it falls back to the regular patrol-tick channel and the pending list is never lost.

**Consecutive early-exit notice**: when two full-repository reviews in a row end early, the operations page shows one informational alert, `code_review_early_exit` (once per day), telling you this failure mode keeps recurring and deserves a look at the review configuration (schedule headroom, concurrency cap) or model behavior; a normally completing run clears the counter. The notice is informational only, and the makeup review is always handled automatically by takeover and the patrol channel.

For details see [Review early-exit takeover](spec/knowledge/domains/code-review-lane/review-early-exit-takeover.md) and [Coverage-gap demotion and resume arming](spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md).

### Review rate-limit storm stop-loss: stop dispatching, no self-review, resume later

When a full-repository review runs many subagents in parallel and the model gateway keeps rate-limiting (several subagents in a row fail immediately after launch), the review triggers its stop-loss: it stops dispatching new subagents at once, collects the results of the shards already in flight, and wraps up with a storm marker appended to its completion line. The remaining files are **not** reviewed by the review agent itself: cramming hundreds of files into a single overnight context is expensive and shallow, and it distorts the coverage numbers.

A stop-loss ending is treated as a coverage gap rather than a success: the run's terminal state is demoted to partial with a coverage-gap alert, and the remaining list enters automatic resume review. The resume runs on the patrol channel at the next tick (right after a storm, backing off for one patrol cycle is the natural choice) with its concurrency reduced to 1 to avoid re-triggering the rate limit; the full-repository fallback watermark only advances after the resume chain has restored full coverage, so the framework never misrecords "the whole repository has been reviewed" before the gap is closed. A windowed review that ends in a storm does not enter the resume chain: the alert still fires, and the unreviewed files are re-covered by the next full-repository fallback run and by re-entering the window when the files change again.

For details see [Full-repo review concurrency and 429 throttling](spec/knowledge/domains/code-review-lane/repo-review-concurrency.md) and [Coverage-gap demotion and resume arming](spec/knowledge/domains/code-review-lane/review-coverage-gap-enforcement.md).

### Fix write hygiene: three writing disciplines for auto-fix

The auto-fix agent follows three writing disciplines when modifying code; after each batch finishes, the framework mechanically scans that batch's branch commits and leaves a trace. The scan only measures and records: it never blocks the batch's merge-back and never triggers a retry:

| Rule | Meaning |
|------|---------|
| No new comments or docstrings | No explanatory comments by default; the only exceptions are ignore markers (`[fenix-ignore:<id>]`) and at most one line explaining a non-obvious behavior change, which must not cite the entry id |
| No ledger id annotations | Never add annotations like `code-review item <id>` to code; existing annotations are not cleaned up in passing (the out-of-list-change ban still applies) |
| Each fix is bounded | A single fix changes at most 30 lines of product code (tests, configuration, and docs not counted); when it genuinely cannot be smaller, say why in that entry's reason field |

The scan produces three metrics: comment lines added, ledger id annotation lines, and oversize entries. Any non-zero value leaves a warning-level log entry and accumulates into the fix chain's chain-level rollup snapshot; when all three are zero an ordinary log line is recorded. Persistently high metrics mean the fixer is quietly inflating code, and you can check the batch commits in the run records.

For details see [Auto-fix lane orchestration](spec/knowledge/domains/code-fix-lane/code-fix-lane.md) and [code-fix agent](spec/knowledge/domains/code-fix-lane/code-fix-agent.md).

### How the mechanisms connect: the complete defense-in-depth chain

Looking back at how the layers connect: declaration lint intercepts format and path errors at the SPEC authoring stage at zero cost, consuming no agent run; gates run structured hard checks at state transitions and report validation, trusting only the data structure and not LLM judgment; runtime guards intercept out-of-bounds operations while agents run, such as worktree isolation, the image read ban, and scenario batching; the self-healing chain automatically restores a schedulable state after abnormal interruptions, covering boot recovery, recovery review, run sweeping, and autostash recycling; and the alert system escalates to humans when self-healing cannot cover the case. Each layer backs up the one before it. For specific thresholds and operational parameters see [Scheduling governance rules](#scheduling-governance-rules); for the complete list of configuration options see the [configuration reference](../reference/09-config.md).

When something blocks you, first work out which layer it came from: for declaration problems edit the document, for report problems look at the classification and evidence, for runtime problems look at the error message and the guards, and for abnormal interruptions look at the self-healing and alert records; in most cases there is no need to rush into another dispatch.

## Scheduling governance rules

When the Fenix daemon schedules SPECs automatically, it is bound by a set of budget, retry, and circuit breaker rules whose purpose is to prevent runaway spending, endless retries, and state churn. Once you understand these rules, you can tell which one is at work when a SPEC stalls and which configuration key to touch. The **scheduling cadence** comes first, that is, which event sources wake a SPEC up and why the fallback scan runs every 30 minutes; the budgets, backoff, and breakers discussed in the sections below all act on top of that cadence.

### Implementer task sheet completion hard gate

An implementer saying "done" does not mean it is actually done. Implementation and fast-track runs must pass the **result artifact hard gate** in addition to exiting normally before they are marked successful: the framework reads the run's result file and checks whether every task in the task sheet is ticked, whether the self-reported completion list matches the ticks, and whether the partial (partially complete) declaration is honest.

**What it catches**: a run that claims success while the task sheet has unticked tasks, whose completion list does not match the ticks, or that uses partial to cover up unfinished items is marked failed. When it cannot finish, the implementer should wrap up as partial and record the unfinished items honestly; partial is not a success, does not enter `implemented`, and goes through the failure and redispatch channel while consuming the implementation attempt budget.

**How it continues after failure**: a hard gate failure does not waste the whole round. The worktree and the run scene are kept, and work resumes in place on the same worktree and session under the existing backoff sequence; the continuation round receives the gap task list and the failure category, so it does not need to re-derive the remaining scope. Consecutive failures are bounded by the existing transient failure backoff and the implementation attempt budget, with no separate retry counter added.

An agent that says "done" without ticking every task in the task sheet, or reports partial while trying to slip into `implemented`, is stopped; after a failure it resumes in place with the gap list, so no whole round is wasted. For details see [Verification completion gate](spec/knowledge/domains/verify-pipeline/verification-completion-gate.md) and [Implementer deliverable gate](spec/knowledge/domains/implementer-lane/implementer-deliverable-gate.md).

### Scheduling cadence: when a SPEC wakes up

Before discussing budgets and backoff, it helps to explain what wakes a SPEC up for dispatch. The answer is primarily event-driven, backed by several layers of timed fallback, rather than a single poll.

#### Wake-up source overview

| Wake-up source | Interval / timing | What it does |
|--------|------------|--------|
| **File watcher** | 2 seconds (compares the `STATE.md` checksum) | Produces an event for the SPEC as soon as its state changes and dispatches it (**normal path**) |
| **Scheduled pickup** | 60 seconds | Checks for SPECs whose `start_after` has expired and dispatches them (SPECs with the `manual` sentinel never take part in expiry detection) |
| **Recovery follow-up review** | 60 seconds | Reviews recovery observation items that are due (see the blind spot below) |
| **Config hot reload** | 30 seconds | Reloads in place when the config file's mtime changes |
| **Auto-archive check** | 300 seconds | Archives SPECs in a final state once they exceed the threshold |
| **Orphan cleanup** | 600 seconds | Recycles leftover worktrees / autostashes |
| **Full scan** | `schedule.poll_interval_minutes` (30 minutes by default), also triggered at daemon startup and on `STATE.md` changes | **Fallback**: scoops up events the watcher missed and the orphaned states that have "no event source" |

The full scan compares every SPEC's state changes in turn and dispatches events, executes recovery actions one by one (redispatching whitelisted orphan `ready` SPECs and rolling back interrupted states), then runs the blockage detection, which includes the recovery follow-up review; a dangling run sweep also runs before each round starts. Every wake-up source in the table except the full scan is **precisely targeted**: it processes whichever SPEC changed. The full scan is an **indiscriminate fallback**, and that is what determines its interval.

#### Why the fallback scan runs every 30 minutes: it is not about cost

The measured data comes from a repository with 192 SPECs and 137 full scans: **median 26.7 ms**, with 100 of them under 100 ms; only two exceeded 5 seconds, and neither was the scan's own overhead (one of them wrapped a remote `git push`, the other was the cold path at daemon startup). At one scan every 30 minutes, the duty cycle is about **0.0015%**.

So the interval is not set by cost; it is a conservative value chosen between "how promptly the fallback catches things" and "how far the side effects of recovery actions spread": the recovery phase of the full scan re-evaluates every SPEC and may redispatch, so if the recovery criteria have a flaw, a shorter interval scales up the damage proportionally. To cut waiting time, add event sources; raising the scan frequency is not the right answer.

#### Known blind spots: two kinds of SPEC have no event source that wakes them up

Every wake-up source above shares one premise: **the change happens to the SPEC itself**. Two kinds of waiting do not satisfy that premise, the dependency-satisfied kind and the recovery-observation-passed kind, so they can only wait for the next full scan, with a worst-case delay equal to the full scan interval.

1. **Dependency satisfied**: SPEC A declares `depends_on: B`; A is skipped and dequeued because the dependency is unmet. Later B enters the accepting state, but that is a state change of **B** and produces no event for A.
2. **Recovery observation passed**: when an observation item is reviewed at expiry, a verdict of "recovered and progressing" only closes the item and dispatches nothing; if the criteria misjudge "implementing at registration, rolled back to ready within the window" as progressing, the SPEC silently lingers in `ready`.

Fixes for these blind spots are already being tracked. If you still see a SPEC sitting in `ready` for a long time while slots are free, first confirm whether it falls into a blind spot before suspecting slots or budgets: check `.fenix/logs/fenix-harness.log`; if it only shows unmet-dependency or recovery-review-passed records and no dispatch record for that SPEC afterwards, you have hit the waiting-for-an-event-source problem.

#### Related parameters

| Parameter | Default | Effect |
|------|--------|------|
| `schedule.poll_interval_minutes` | 30 | Fallback full scan interval (hot reload) |
| `pm.recovery.followup_check_minutes` | 15 | Closure review window after automatic recovery |
| `pm.recovery.ready_stall_threshold_minutes` | 20 | Threshold for judging a false-ready linger |
| `agents.max_concurrent` | 5 | Concurrency cap on agent runs in flight at the same time (see the next section) |

The 2-second file watch, the 60-second scheduled pickup and recovery review, the 300-second archive check, and the 600-second orphan cleanup are all code constants and cannot be configured.

A state change triggers dispatch within about 2 seconds; if a SPEC sits in `ready` with free slots, first confirm whether it is in the dependency-satisfied or recovery-review blind spot before suspecting concurrency or budget. For details see [Full scan and recovery resilience](spec/knowledge/domains/dispatch-scheduling/full-scan-resilience.md).

### Priority and concurrency

Scheduling uses a **relaxed-priority parallel** strategy: task X is dispatchable if and only if there is no active task more important than X. Tasks within the same priority run in parallel up to the `agents.max_concurrent` cap; different priorities also run concurrently: as long as a slot is free and no more important task is active, a low-priority SPEC does not have to wait for every higher-priority SPEC to finish. A task that is already running is never preempted by a newly arrived higher priority.

The dispatch queue supports aging: the longer an entry waits, the more its priority tier is relaxed for comparison, which opens a dispatch window for low-priority tasks that keep getting blocked by high-priority ones. Active tasks do not age; entries in the same tier are dispatched first in, first out; aging lives only in memory, and when the daemon restarts and rebuilds the queue the clock starts from zero. Priority is visible in the Dashboard and in `/fenix-status`, and you can adjust it directly on the SPEC detail row in the Dashboard.

A high-priority SPEC does not block every low-priority task; as long as a slot is free, low-priority tasks still run. If your SPEC has been waiting a long time, you can raise its priority or, when concurrency is full, wait for it to age into a window naturally. For details see [Priority parallel scheduling](spec/knowledge/domains/dispatch-scheduling/priority-parallel-scheduler.md) and [Dispatch queue aging](spec/knowledge/domains/dispatch-scheduling/dispatch-queue-aging.md).

### Three kinds of budget

| Budget | Configuration key | Behavior | When exhausted |
|------|--------|------|---------|
| **Implementation attempt budget** | `agents.impl_run_budget` | Cap on the number of implementation run starts per SPEC across repair cycles (including the first implementation and every repair round, and including retry attempts within a single dispatch) | `blocked` + a human alert; no more automatic redispatch |
| **Token budget** | `agents.token_budget_millions` | Cumulative input token budget per SPEC (in millions); a reminder alert at 80% and an escalation alert at 100% | No automatic freeze; a human decides the disposition |
| **Daily run limit** | `agents.daily_run_limit` | Daily cap on the total number of agent runs (0 means unlimited) | Dispatch stops for the day |

There is also an **exemption that does not consume budget**: verification failure rounds judged to be infrastructure problems (infra) do not count toward the verification failure freeze decision, and the budget for the corresponding verification run is refunded; the reconciliation record lands in `STATE.md`. See the "infra failure budget exemption" section of [Verification system](05-verification.md).

Budgets constrain runaway spending in several places: once the implementation attempt count is capped the SPEC goes to `blocked` and waits for you; the token budget raises alerts at 80% / 100% but does not freeze automatically, leaving the disposition to you; once the daily run total hits its cap no more dispatches happen that day; and failure rounds caused by environment problems are refunded and do not count against budget. For details see [Per-SPEC implementation budget](spec/knowledge/domains/run-resilience/per-spec-impl-budget.md) and [Token budget governance](spec/knowledge/domains/cost-observability/token-budget-governance.md).

### Retries, backoff, and instant-failure cooldown

Failure retries are controlled by `agents.max_retries`, which sets the maximum number of retries for a failed agent run. Dispatch lock conflicts back off incrementally per `pm.dispatch_backoff_schedule`, default `[30, 120, 600]` seconds: when dispatching an implementer hits worktree already active, the wait interval lengthens step by step without consuming the attempt quota; if the lock is still unavailable after the sequence is exhausted, a dispatch-stalled signal is triggered for escalated disposition.

The instant-failure cooldown targets runs that "fail right after starting". Such a run enters a cooldown period during which any redispatch of implementer / fast-track / planner-plan / verifier is skipped; the repair channel does not go through the queue, so it checks the same cooldown directly before dispatch. This prevents the fail, redispatch, fail again kind of thrashing.

**Signal-death cooldown**: when the same SPEC ends "by signal death" 3 times in a row, that is, the process is killed by a signal such as Exit 143, and it was neither a manual stop nor a framework-initiated termination, it enters a 600-second cooldown. During the cooldown every agent type's redispatch is skipped and no budget is consumed; it recovers automatically at expiry and raises a major alert, throttled to once per 15 minutes. If it coincides with the instant-failure cooldown, the later expiry applies.

When the worktree is occupied, a run dies right after starting, or the process is killed by a signal, the scheduler backs off on its own instead of immediately redispatching and burning money; if you see a SPEC sitting briefly in `ready` without being dispatched, one of these cooldowns may be in effect, so wait a moment or check the logs to confirm. For details see [Dispatch retry accounting](spec/knowledge/domains/dispatch-scheduling/dispatch-retry-accounting.md) and [Instant failure cooldown](spec/knowledge/domains/dispatch-scheduling/instant-fail-cooldown-full-lane-gate.md).

### Transient failure circuit breaker and gradual unseal recovery

A provider, that is an LLM route, that keeps erroring triggers the circuit breaker; lifting the breaker follows a gradual recovery sequence, the "transient unseal", and does not happen instantly.

1. **Unseal hold**: after unsealing, it first waits for a backoff of `agents.transient_unseal_backoff_base_seconds` (60 seconds by default) multiplied by the number of unseals, capped at `agents.transient_unseal_backoff_max_seconds` (600 seconds by default);
2. **Probe observation window**: only the highest-priority probe is let through; the window is `agents.transient_unseal_probe_window_seconds` (120 seconds by default), and a new failure with the same fingerprint recorded inside the window means the probe has failed;
3. **Staggered release**: once the probe passes, backlogged dispatches are released one by one at the `agents.transient_unseal_release_stagger_seconds` cadence (30 seconds by default) to avoid a thundering herd;
4. **Steady open**: if no new failure occurs within the stable window `agents.transient_unseal_stable_window_seconds` (1800 seconds by default), the unseal count decays accordingly.

Every `agents.transient_unseal_*` key is available: setting `backoff_base_seconds` to 0 disables the whole unseal cadence, so everything is released as soon as the breaker lifts; setting `release_stagger_seconds` to 0 only cancels the staggering, while the hold and the probe observation window remain. When the breaker trips again, all of these intermediate states are discarded and the sequence starts over.

**Where to look first**: if a SPEC sits in `ready` and is not dispatched for a long time while concurrency slots are free, check `.fenix/logs/fenix-harness.log` for an unseal hold record first; it tells you that queued dispatches are being held. What you are seeing may be a provider channel still in hold, in its observation window, or in staggered release, not a scheduling or budget problem.

After the provider recovers, backlogged tasks go through the probe first and are then released gradually in a staggered way instead of surging out all at once; if your SPEC is not dispatched during this period, check the logs to confirm whether it is in the unseal cadence before blindly redispatching. For details see [Transient unseal recovery](spec/knowledge/domains/provider-models/transient-unseal-recovery.md).

### Timeout liveness supervision

`agents.timeout_supervision` is on by default. When a run reaches `run_timeout_seconds` it is not killed outright; a set of rules is applied first: it is terminated if the total wall-clock time has reached `absolute_max_seconds` or it has already been extended `max_extensions` times; it is judged stalled and terminated outright if there were zero run events within `judge_window` seconds; otherwise an LLM decides whether the run is still making progress, and if it is the run is extended by `extension_seconds`, while if it is stalled or the judge is unavailable it is terminated with evidence left behind.

A run may still be running on an extension after its timeout, so "running" in the Dashboard does not mean it is hung; a run that has genuinely stalled is terminated and leaves evidence behind. For details see [Timeout liveness supervision](spec/knowledge/domains/run-resilience/timeout-supervision.md).

### Run stop-loss (run-stall budget)

Timeout liveness supervision answers "should a run be extended after it times out"; run stop-loss covers the other side, namely **whether a run that has not timed out but keeps spinning at low efficiency should be cut short early**. The semantics are as follows:

1. **The cancel flag applies across attempts**: after a run is cancelled, an in-place retry in the same slot does not revive it; registering a cancel for a run that is not in flight takes effect the same way;
2. **In-place retries yield**: when the half-finished output of parallel scenario authoring has been quarantined and marked for discarding, a retry run that detects this yields and exits on its own instead of overwriting the new round's artifacts;
3. **Compound stall check**, either hit stops the run: several consecutive slow round trips of ≥120 seconds within the observation window, or a stall ratio over half with no artifact file progress for longer than the window in minutes. On a hit it writes a WIP checkpoint, terminates the run, and ends in an error final state annotated as a stall stop-loss.

| Configuration key | Default | Effect |
|--------|--------|------|
| `agents.run_stall_budget_enabled` | `false` | Master switch (off by default, hot reload) |
| `agents.run_stall_budget_stalls` | `5` | Number of stalls allowed within the observation window |
| `agents.run_stall_budget_window_minutes` | `10` | Observation window length (minutes) |

The relationship with timeout liveness supervision: supervision "reviews at expiry and may extend"; once stop-loss is on, a stalled run is terminated proactively within the observation window and cannot drag on forever through extensions.

Once `agents.run_stall_budget_*` is on, a run that spins for a long time is proactively stopped within the observation window and leaves a WIP snapshot behind, so it does not keep burning money; it is off by default and you turn it on as needed. For details see [Run stop-loss](spec/knowledge/domains/run-resilience/run-stop-loss.md).

### Manual draft promotion

By default, a SPEC registered as `drafted` is promoted to `ready` automatically and scheduled for implementation right away. For important changes you can switch draft promotion to manual approval, so the SPEC stays in the draft state for someone to read and is released once confirmed; if you prefer to keep everything fully automatic, just leave the default.

**Configuration switch**: `gates.promote_mode`, default `auto`, hot reload, adjustable on the "Approval" tab of the settings page; its values mean the same as `gates.approve_mode`.

- `auto`, the default: a SPEC is promoted to `ready` automatically after registration and scheduled;
- `manual`: the SPEC stays in `drafted`, is neither promoted nor dispatched, and writes no error; this is designed behavior, not a fault.

**How to release**, pick one:

1. **Dashboard project page**: click the "Promote to ready" menu item for a SPEC in `drafted`; after confirmation the softening pass, lint, and state transition run;
2. **CLI command**: `python3 bin/fenix_cli.py promote <spec> [--project <path>]`, defaulting to the current directory;
3. **`/fenix-ready` skill**: run `/fenix-ready <spec>` in a Claude Code session to read the draft first and then release it.

**Lint interception**: promotion still runs the full lint, covering declaration shapes and tasks parseability; on a violation the SPEC stays in `drafted` and the error details are written to STATE, where you can see them in the Dashboard or CLI feedback. Fix it and promote again. After you switch `promote_mode` back from `manual` to `auto`, the recovery phase of the next fallback scan promotes the existing SPECs sitting in `drafted` automatically, so you do not have to do it one by one.

For important changes you can review the draft before releasing it, and it will not be dispatched automatically; after switching back to auto, no existing draft is left behind, they are all promoted in the next fallback scan. For details see [Draft promotion gate](spec/knowledge/domains/spec-lifecycle/draft-promotion-gate.md) and [Manual SPEC promotion](spec/knowledge/domains/spec-lifecycle/manual-spec-promotion.md).

### Manual SPEC activation (pending activation)

Scheduled pickup, that is `start_after` set to an ISO8601 time, can express "pick up after this absolute point in time", but it lacks the option "never expires, wait until a human says so". The `start_after` value range gained the sentinel value `manual` for exactly that.

A SPEC with `start_after: manual` **never expires** and is never picked up by the scheduler; it enters scheduling only after a human activates it. It shares the "deliberate waiting" semantics with scheduled pickup and freezing: it writes no error, flips no state, and triggers no alert patrol. The scheduling semantics of `depends_on` are unchanged, and only a dependency marker is shown in the list. Whether promotion is held back is decided by `gates.start_after_scope`, see the [configuration reference](../reference/09-config.md#gates):

| Tier | Behavior |
|------|------|
| `dispatch`, the default | Only holds back implementation dispatch: the pending-activation SPEC is promoted and reviewed as usual, then stops at `ready` after the review passes and is not dispatched for implementation until a human activates it |
| `full` | Holds back promotion and review together: the pending-activation SPEC stays in `drafted`, and promotion and review both wait for human activation |

Under either tier, **the "no automatic implementation" guarantee always holds**: `ready + manual` is never dispatched.

The activation entry points are as follows.

| Entry point | Operation |
|------|------|
| Dashboard "Change state" dialog | The "Activate (schedule now)" button in the scheduling section (two-way: you can also "set as pending activation") |
| CLI | `python3 bin/fenix_cli.py activate <spec> [--project <path>]` |
| `/fenix-new` | The third timing option, "manual activation" (writes `start_after: "manual"` at registration) |
| evo approve proposal | "Manual activation", one of the three timing options in the "Approve proposal" dialog |
| `/fenix-ready` | Optional manual activation when releasing (this skill lives in `~/.claude/skills/fenix-ready/` and is maintained independently outside the repository; if your environment does not offer this option yet, you need to do it manually) |

Activation sets `start_after` from `manual` to empty and wakes dispatch immediately; the daemon usually picks it up within 1 second. A successful response, that is API 200 or CLI exit 0, only means `start_after` has been cleared; if the immediate wake-up signal failed to be written, the response carries a `warning` explaining that the SPEC is activated but will be dispatched by the next fallback scan, no later than 30 minutes by default, that is `schedule.poll_interval_minutes`. The frontend and the CLI phrase their message accordingly and never claim "scheduling resumed immediately" unconditionally. Wake-up signals left over after a long downtime are recycled on recovery and do not trigger a burst of dispatches.

A SPEC you have thought through but do not want to run yet can be set as pending activation, and it will not enter implementation on its own; if the immediate wake-up fails to be written after activation, you see an explicit warning telling you it will be dispatched no later than the next fallback scan. For details see [Manual SPEC activation](spec/knowledge/domains/spec-lifecycle/spec-manual-activation.md) and [Scheduling wake-up signal](spec/knowledge/domains/dispatch-scheduling/scheduling-kick-signal.md).

### SPEC proposal review gate

In the draft promotion chain, after softening plus lint and before entering `ready`, there is also a **proposal-level review**: an independent `spec-review` agent reads the SPEC's `proposal.md` / `design.md` / `tasks.md` and makes a single-round, read-only judgment of the proposal's **goal fit**, **holes**, and **regression risk**, keeping directional risks out of implementation. Mechanical lint only cares about "what the declared paths look like"; proposal review cares about "whether this path can work".

**Review trigger**: by default `gates.spec_review_mode: auto`, and every SPEC enters review at draft promotion; review is skipped and the SPEC goes straight to `ready` only when all of the following conditions hold:

1. `mode == fast-track`, that is the `.spec.yaml` execution mode;
2. The number of capability directories is ≤ 1;
3. The number of deliverable declaration entries is ≤ 3;
4. **The name does not carry the `evo-` prefix**.

The `evo-` prefix is a **hard veto**: SPECs produced in bulk by self-evolution must be reviewed even when they satisfy the first three conditions, because they lack human endorsement of the proposal. When a field is missing, the conservative choice is "do not skip", and when a criterion is misjudged the bias is toward reviewing too much rather than missing a review. With `gates.spec_review_mode: never` all reviews are skipped; this is the overall escape hatch, see the [configuration reference](../reference/09-config.md#gates). Whether a SPEC whose `start_after` has not expired enters review is decided by `gates.start_after_scope`: the `dispatch` tier is the default, and scheduled or pending-activation SPECs enter review as usual and get the review verdict early while implementation waits for expiry; under the `full` tier they stay in `drafted`, and are promoted and reviewed only at expiry or activation.

The review verdicts and where they lead are as follows.

| Verdict | Meaning | Where it goes |
|------|------|------|
| `approved` | The proposal is viable and unchanged | `ready` |
| `repaired` | The proposal is viable and the reviewer patched the fixable holes in place | `ready`; the changes stay in the git working tree and can be audited with `git diff` |
| `rejected` | There is a directional risk or a fatal hole | Frozen and handed to a human, with `frozen: true` plus a human escalation alert; the error embeds the `spec-review-rejected:` marker, see [Lifecycle](../getting-started/03-lifecycle.md#the-two-meanings-of-blocked) |

**Failures and rejections are kept strictly apart**: a review run that did not complete on its own, for example a non-zero exit, a missing or empty result file, or an out-of-bounds write, **does not count as a rejection**; retries are capped at 3 in total, that is the first attempt plus at most 2 retries, and once exhausted the SPEC is frozen and handed to a human with the `spec-review-incomplete:` marker embedded in the error. The two are told apart at a glance in the Dashboard: `rejected` needs a human to read the proposal and rule on it, `incomplete` needs a human to look at why the reviewer did not run.

The manual recovery paths for review-related freezes are as follows.

| Path | Scope | Behavior |
|------|------|------|
| Unfreeze | The only recovery path for a review-frozen `blocked` | Unfreezing from the Dashboard or CLI parses "original state reviewing" → restores `reviewing` → automatically redispatches the review; the review record was already cleared at freeze time |
| `blocked → reviewing`, re-review | Open only to historical `blocked` entries whose error prefix is `spec-review-*` **and that are not frozen** | The entry points are the "Re-review" menu item on the Dashboard project page and the CLI `review` command; frozen entries are refused on this path with the message `SPEC 已冻结`, see [Lifecycle](../getting-started/03-lifecycle.md#recovering-from-review-related-freezes-unfreeze-rather-than-re_review); other `blocked` entries, that is breaker trips, merge failures, or manual freezes, are not open, so that one slip does not push a SPEC stopped by the breaker back into the automated chain |
| `blocked → ready`, release on human authority | Existing semantics preserved | After a human rules, the SPEC is released straight into scheduling |

During the review the SPEC is in the interrupted `reviewing` state. A daemon restart rolls it back to `drafted` automatically to go through the promotion chain again, and whatever the reviewer patched is reviewed once more on the basis of the improved proposal.

Big changes and self-evolution `evo-` SPECs get an independent review round before implementation; `rejected` and `incomplete` both go to a human but mean different things: the former asks you to read the proposal and rule on it, the latter means the reviewer did not run, and unfreezing or re-reviewing along the review-freeze recovery path is enough. For details see [SPEC proposal review gate](spec/knowledge/domains/spec-lifecycle/spec-review-gate.md).

### merge repair channel and circuit breaker

Merge failures are retried with exponential backoff, `pm.push.retry_backoff_seconds` defaulting to `[300, 900]`; once consecutive failures reach `merge_breaker_threshold`, automatic merge is blocked and handed to a human, and a critical-level `merge_streak` distress signal is raised. That threshold reuses `agents.merge_breaker_threshold`, default 2. In practice: after a few consecutive merge failures on the same SPEC, automatic retries stop and a red alert goes out telling you to check the root cause of the git conflict; the framework does not keep retrying blindly.

After consecutive automatic merge failures the framework stops and waits for you to resolve the conflict instead of retrying forever; when you get a `merge_streak` alert, check the root cause of the git conflict and release after fixing it. For details see [Merge circuit breaker](spec/knowledge/domains/worktree-vc/merge-circuit-breaker.md).

### SPEC concurrent in-flight guards

When proposal review and implementation run at the same time, the framework uses a set of guards to keep them from stepping on each other.

| Guard | Behavior |
|------|------|
| Review wrap-up does not send an implementing SPEC back | If the SPEC has already advanced to `implementing` / `implemented` / `testing` when the review verdict lands, the rollback action is skipped; the review result is recorded and the skipped review result (state and result path) is registered in STATE, and only the review run fields are cleared |
| Check for an in-flight review before dispatching implementation | Before dispatching implementation it probes the process table, the review stream file, and the queued entries of the active review registry in turn; stale records and probe errors are let through. On a hit the entry stays in the queue without consuming a dispatch attempt and waits for the review to finish first |
| Backfill the transition at implementation merge wrap-up | If the implementation merge wrap-up finds the SPEC still in `ready`, the window where the review wrap-up was half a step late, it first backfills the `ready → implementing` transition and then advances to `implemented`, keeping the state trajectory complete and auditable |

When review and implementation run at the same time, they never overwrite each other's state or consume dispatch counts twice; if the review arrives late, its result is recorded and the implementation that has already started is not sent back. For details see [SPEC concurrency governance](spec/knowledge/domains/spec-lifecycle/spec-concurrency-governance.md).

### fix family convergence

Fix branches with the `fix-` prefix can spawn recursively, as in `fix-x` → `fix-fix-x` → …, but they are bounded by both a depth and a width cap: `pm.family.max_depth` defaults to 3 and `max_width` to 2. When a branch crosses the line, automatic creation is aborted and the `family_explosion` signal is raised for a human. This rule prevents "unfixable fixes spawning forever": failure at every layer ends in human disposition instead of burning more money.

A repair chain never nests endlessly and burns money; if the same problem cannot be fixed no matter how many times, you see the `family_explosion` signal and a human needs to step in and deal with the root cause. For details see [Fix family convergence](spec/knowledge/domains/code-fix-lane/fix-family-convergence-governor.md).

### Alert severity routing

Distress signals follow different paths by severity.

- `critical` / `major` → summon the Administrator; a successful disposition closes the alert automatically; a failed disposition enters the escalated disposition chain, where the Arbiter reproduces and rules on the case; if the Arbiter's ruling holds, the alert closes automatically; if the ruling fails or the quota is exhausted, it escalates to a human alert → red Dashboard banner + ops log.
- `minor` / `auto-resolve` → automatic resolution → red Dashboard banner + ops log.

The severity and meaning of each signal are as follows.

| Signal | Severity | Meaning |
|------|--------|------|
| repeated_failures | major | The same SPEC keeps failing |
| flapping | major | State machine idle loop (ready↔implementing) |
| stuck | major | A run is hung |
| merge_streak | critical | Merges keep failing |
| blocked_stuck | critical | Lingering in blocked |
| daemon_errors | critical | Daemon error |
| family_explosion | major | SPEC fix family explosion |
| dispatch_stalled | major | Dispatch has stalled |

To keep the same signal from summoning again and again and burning money, summoning the Administrator has a cooldown configured by `admin.escalation_cooldown_minutes`, 60 minutes by default. For alert detection logic, lifecycle closure, and the denoising mechanism see [Alert system](#alert-system-escalating-to-humans-when-self-healing-cannot-cover-it).

Different severities follow different disposition chains, and not every signal calls the Administrator; repeated summons of the same signal are limited by the cooldown, so what you mainly need to watch are the entries escalated to humans in the red banner and on the ops log page.

### Manual adjudication when all verification failures are attributed to the environment

When the judge rules that the verification failures are "all environment, no product bug" and there is no manual release on record, the framework holds back `verified` and **stops to wait for your ruling the first time this happens**, because re-verifying over and over produces no new information while the environment stays the same. The SPEC stays in `implemented`, and the alert carries the following options:

| Option | Meaning |
|------|------|
| `grant_env_exemption` (grant the env exemption) | Confirm the failures are really environmental and cannot be fixed: the release decision is recorded and the verification rerun is reset |
| `manual_fixed_reverify` (fixed by hand, reset the verification rerun) | A human has fixed the environment: the scenario and verification counters are cleared and the verification rerun is reset, and the next round is judged on real results |
| `abandon` (revoke and discard) | Give up on the SPEC (soft-deleted to the archive, with a disposition trail; it cannot be auto-recovered) |

After you grant the exemption, if the re-verification is again judged all-environmental, the framework finds this fresh release record and lets the SPEC through to `verified` on that basis; the verification report carries a disposition back-link recording the releaser's choice and audit text. Without a release record `verified` is never reached: an exemption cannot approve itself. The same escalation also summons the Administrator to check the verification environment automatically; when that competes with your manual ruling, "the most recent release record for the same SPEC" wins, and the full trail is auditable.

When every verification failure is judged environmental, the framework neither lets it through automatically nor re-verifies forever; the SPEC stays in `implemented`, and you decide from the alert options whether to grant the exemption, fix the environment and re-verify, or abandon the SPEC. For details see [Verdict env exemption and the admin escalation handshake](spec/knowledge/domains/verdict-adjudication/verdict-env-exemption-handshake.md) and [Inconclusive loop escalation](spec/knowledge/domains/verdict-adjudication/inconclusive-loop-escalation.md).

### Related documents

- [Configuration reference](../reference/09-config.md) — defaults, ranges, and how they take effect for all the keys above
- [Dashboard handbook](08-dashboard.md) — alert banners and disposition entry points
- [Files and data map](../reference/10-artifacts.md) — where alert records such as `admin_alerts.json` live
- [Security and privacy](17-safety-privacy.md) — the anti-self-approval design baseline, the sensitive surface of persisted data, and external call boundaries
- [Verification system](05-verification.md) — the verification pipeline, scenario freezing, and the infra failure budget exemption
- [Lifecycle](../getting-started/03-lifecycle.md) — the state machine, freeze semantics, and recovery entry points
