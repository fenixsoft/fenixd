# Lifecycle and state machine

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This chapter explains every status name you will see on the list page: which stage the SPEC has reached, what you should do, what the framework does behind the scenes, and where to go when it is stuck. Fenix models the complete lifecycle of a SPEC, from proposal to release, as a finite state machine with **11 states**. This chapter covers every state and legal transition, the send-back and fix loop, human interventions such as freeze and cancel hold, as well as restart recovery and Hooks.

## State overview

![SPEC lifecycle state machine: the automatic progression zone starts at drafted, passes through plan review into reviewing, and on approval reaches ready; after scheduling it enters implementing, and when implementation completes it becomes implemented; during verification it is testing, and when the gate passes it becomes verified, then automatically advances to done; when verification finds defects it enters bug-found and is sent back to implementing, forming a fix loop; the human-wait zone contains blocked and done waiting for /fenix-approve approval, and blocked returns to ready or reviewing through human recovery; the terminal state is pushed.](../../diagrams/en/state-machine.svg)

Every status name on the list page has a clear entry path and exit path. Think of the state machine as a road map: each state name is what the framework calls it, and the sections below explain each one in terms of "what seeing it means / what you need to do / what the framework is doing".

## Each state explained

### drafted

![Status tags on the list page: Done awaiting approval, Pushed already pushed, and the Mode column showing fast-track](../../images/01-ledger-done.png)

**Seeing it on the list page** means the SPEC was just created; proposal, design, and tasks.md are being generated or have been written and are waiting for promotion; it has not entered the scheduling pool yet.

**On your side**, open the three documents and confirm the plan is what you expected; if you have set `gates.promote_mode` to `manual`, let it through by clicking "Promote to ready" in the Dashboard or running `python3 bin/fenix_cli.py promote <spec>`. Automatic improvement SPECs with the `evo-` prefix also enter this pipeline as `drafted`; whether to accept them is decided by you in "Improvement candidates" on the Config page.

**On the framework side**, it generates or refines the three documents; at promotion it applies softening and the declaration lint, downgrading non-deliverable path declarations to references, and checks that the Deliverables paths and the tasks are parseable. If plan review is not skipped, the SPEC then enters `reviewing`; otherwise it goes straight to `ready`. The self-evolution chain is only enabled on self-hosted daemons; for configuration, see the [Configuration reference](../reference/09-config.md#self_evolution-framework-self-evolution).

### reviewing

**Seeing it on the list page** means an independent spec-review Agent is reading the SPEC's proposal.md, design.md, and tasks.md and running a single-pass, read-only review of the plan's **goal fit**, **holes**, and **regression risk**.

**On your side** there is usually nothing to do; wait for its verdict. If the review is rejected or the review did not run to completion, the SPEC is frozen and handed to a human, which is the `blocked` state described below; after you read the reason in error and revise the plan, unfreeze it in the Dashboard and it automatically re-enters review.

**On the framework side**, a verdict is produced. `approved` (the plan is viable) and `repaired` (the reviewer patched it in place) move to `ready` and proceed to implementation scheduling; `rejected` (there is a directional risk) stops at `blocked` waiting for a human verdict, with the error carrying the `spec-review-rejected:` prefix. A review run that fails the result hard gate or the write-boundary check counts as incomplete and is retried automatically; if it still has not run to completion after 3 attempts in total (including the first), the SPEC is also frozen and handed to a human, with the error carrying the `spec-review-incomplete:` prefix.

> **Skip allowlist**: The review is skipped only when all four conditions hold, and the SPEC goes straight to `ready`. The four are `mode == fast-track`, at most 1 capability directory, at most 3 Deliverables entries, and a name without the `evo-` prefix; `evo-` is a hard rejection. With `gates.spec_review_mode: never` the review is turned off entirely and every SPEC goes straight from `drafted` to `ready`.

### ready

**Seeing it on the list page** means the design is complete and the SPEC is waiting to be scheduled; a SPEC that tripped the circuit breaker also returns here after human recovery.

**On your side** there is usually nothing to do. If it stays at `ready` for a long time, first confirm whether the concurrency slots are full, whether a `start_after` that has not yet expired or pending manual activation is set, and whether the SPEC is frozen; for symptoms and dispositions see [FAQ item 1](../runbooks/12-faq.md#1-spec-stuck-in-ready-and-not-dispatched). To postpone implementation until a given time or until someone says go, set `start_after` first; when the value is `manual` it is never picked up automatically and must be activated by hand in the Dashboard.

**On the framework side**, the PM engine dispatches it by priority; once the conditions are met it enters `implementing`.

### implementing

**Seeing it on the list page** means the implementer, or the fast-track, repair, and code-fix lanes, is writing code in an isolated worktree, or is fixing merge conflicts.

**On your side** there is usually nothing to do. To stop the whole SPEC immediately, freeze it in the Dashboard; this terminates every Agent running under it and preserves the scene through a WIP checkpoint. To cancel only the current run, cancel it and the SPEC enters the cancel-hold state, which you later unlock with "Resume". If it entered `blocked` because the budget was exhausted, read error to decide whether to adjust the configuration, change the plan, or recover manually.

**On the framework side**, it dispatches the implementation run; after a successful implementation it writes this round's implementation branch into STATE before merge-back, then merges back into the main tree and moves to `implemented`. The exits from here are: implementation complete goes to `implemented`; a retry goes back to `ready`; reaching the implementation attempt budget or being frozen by a human goes to `blocked`. A merge conflict moves the SPEC into the repair lane, where it is fixed on the original implementation branch.

### implemented

**Seeing it on the list page** means the code has been merged back into the main tree and is waiting for the verification pipeline to start.

**On your side** there is usually nothing to do beyond confirming that the project's `verify.yaml` contract works; for how to write one, see the [Verification system](../guides/05-verification.md).

**On the framework side**, it moves to `testing` once the verification pipeline starts; during that time planner-plan plans the verification scenarios, and verifier builds and starts the instance under test, runs the scenarios, and produces a report.

### testing

**Seeing it on the list page** means the verifier is building and starting the instance under test and running the verification scenarios one by one.

**On your side** there is usually nothing to do; if verification keeps failing, hangs, or the result looks suspicious, follow [FAQ item 5](../runbooks/12-faq.md#5-verification-keeps-failing-and-fixes-do-not-work), or freeze or cancel the SPEC.

**On the framework side**, it runs the pipeline as build → start → readiness probe → run scenarios → produce report; when it finishes, the gate judge delivers a verdict: a pass moves to `verified`, and a found defect moves to `bug-found`; if the instance under test is unreachable or the report is missing, the gate intercepts and the status does not advance.

### verified

**Seeing it on the list page** means the gate has ruled that verification passed and the SPEC is about to advance automatically to `done`, unless tasks.md still has unchecked tasks holding it here.

**On your side**, what needs handling is the task gap. If it is stuck at `verified` because of a task gap, the error carries the `task-gap:` prefix, for example `task-gap:未完成任务：4.5、5.1`; this is a structural shape, not a failure: documentation, Dashboard UI, and supplementary-test tasks never had verification scenarios in the first place, so an all-green verification and an unfinished task list can coexist. When you confirm the gap tasks really do need to be done, confirm in the "Reflow" block of the Dashboard's "Change status" dialog, or run `python3 bin/fenix_cli.py reflow <spec> [--project <path>]`, to reset the SPEC to `ready` and dispatch an implementer again. A SPEC not in `verified`, an error without the `task-gap:` prefix, a frozen SPEC, or a duplicate call are all rejected with a reason.

**On the framework side**, it runs the task completion gate before advancing `verified → done`; when there are unchecked numbered tasks and the implementer has no completion record, the gate holds the SPEC at `verified` with the `task-gap:` prefix, and with no gap it advances automatically to `done`. Reflow changes the status back to `ready` and clears error, without touching the implementation attempt budget counter, the freeze/unfreeze state, or the scheduled pickup fields; the gap tasks remain incomplete, the daemon then dispatches an implementer again to take over the remaining tasks, the cost of the rerun is honestly counted against the implementation attempt budget, and a traceable record is appended to `.fenix/PROJECT_LOG.md`.

> **Gate escape hatch**: When the verification completeness gate finds that verification progress is incomplete, that is, the number of completed scenarios is smaller than the total, the framework automatically sends the SPEC back to `testing` to resume from the checkpoint; this transition is triggered only by the gate itself, you cannot execute it directly from the Dashboard or the CLI, and you cannot use it to bypass the verification gate.

### bug-found

**Seeing it on the list page** means verification found defects, the verification report gate let them through, and the SPEC has entered the fix loop.

**On your side** there is usually nothing to do; if the fix keeps failing, check the root cause per [FAQ item 5](../runbooks/12-faq.md#5-verification-keeps-failing-and-fixes-do-not-work).

**On the framework side**, it dispatches the `fix-<name>` fix branch to the implementer for an in-place fix; once the fix is done the SPEC goes straight back to `implemented` for re-verification, and when the fix is redispatched it goes back to `implementing`. The fix family has depth and width limits, depth 3 and width 2 by default, to prevent unlimited forking; exceeding them triggers the `family_explosion` predicament signal and hands the SPEC to a human.

### blocked

**Seeing it on the list page** means this is the only "waiting for a human" state; the automatic chain no longer advances here. The Dashboard uses the "Frozen" and "Blocked" tags to distinguish the two meanings; see [The two meanings of blocked](#the-two-meanings-of-blocked) below.

**On your side**, when you see the "Frozen" tag, handle the reason in error: revise the plan for a rejected review, check the budget for an exhausted budget, add the missing content for missing content, then unfreeze or resume in the Dashboard; when you see the "Blocked" tag, first confirm whether the admin patrol has stepped in automatically; if nothing happens for a long time, click "Call in Admin" to wake the administrator manually, or handle it as the error suggests.

**On the framework side**, it no longer rewrites frozen items; every automatic chain skips them, and so does the admin patrol; an ordinary block is fixed automatically by the administrator, woken by the admin patrol after a timeout. Every stall that enters `blocked` is explicitly classified as either frozen or blocked, and a bare blocked that is neither frozen nor in need of admin never occurs.

### done

**Seeing it on the list page** means verification has passed and the SPEC is waiting for you to let it through before the final approval.

**On your side**, run `/fenix-approve` to review the implementation diff and push to the remote repository; to hold off, let it stay at `done`. If you set `gates.approve_mode` to `auto`, the framework pushes automatically and skips the confirmation.

**On the framework side**, it waits for human approval or the automatic push; once approved and pushed it moves to `pushed`. Hooks can trigger actions you have configured when the SPEC enters `done`; see [State change events and Hooks](#state-change-events-and-hooks).

### pushed

**Seeing it on the list page** means the terminal state has been reached; the deliverable has been pushed to the remote repository and the SPEC lifecycle ends here.

**On your side**, you can archive the SPEC directory with `/fenix-archive`; then do the knowledge backfill and retrospective per [After push](../scenarios/35-after-push.md).

**On the framework side**, it no longer takes part in scheduling; a state change event is still published when this state is entered, so Hooks can run their wrap-up actions.

## Full transition table

| Current state | Allowed targets |
|---------|-----------|
| drafted | ready, reviewing |
| reviewing | ready, blocked |
| ready | implementing |
| implementing | implemented, ready (retry), blocked (circuit breaker or freeze) |
| implemented | testing |
| testing | verified, bug-found |
| bug-found | implementing (fix), implemented (re-verify after fix) |
| blocked | ready, reviewing |
| verified | done |
| done | pushed |
| pushed | (none, terminal state) |

## Send-back and fix loop

After verification fails, the SPEC enters `bug-found` and the fix loop begins:

1. The verification report explains the root cause of the defect;
2. A fix branch (with the `fix-<name>` suffix) is dispatched to the implementer for a fix;
3. Fix complete → `implemented` → the verification pipeline runs again;
4. Verification passes → `verified` → `done`.

> The fix family has depth and width limits (depth 3 and width 2 by default) to prevent unlimited forking. Exceeding them triggers the `family_explosion` predicament signal and hands the SPEC to a human.

## Freeze and unfreeze

A freeze is triggered by the SPEC freeze action in the Dashboard; there is no CLI subcommand for a manual freeze. The status is written as `blocked` with the `frozen: true` marker and an error with a canonical prefix. A freeze immediately terminates every Agent running under the SPEC, including review and verification, implementation and fix, and preserves the scene through a WIP checkpoint; while frozen, every rewrite of the status by an automatic chain is blocked, and the only way out is to unfreeze. Unfreezing is also done in the Dashboard: click the "Unfreeze" action on the SPEC row, or lift the schedule in the freeze management dialog, and a scheduled freeze is lifted automatically by the daemon when it expires. Unfreezing restores the pre-freeze state and clears error; running unfreeze on a SPEC that is not frozen has no effect, so you can call it without worry. After unfreezing, if the retained branch still has unmerged commits, the framework automatically continues on the retained branch, with no need to start from scratch.

![The action menu on a ledger row: Document, Change status, Call in Admin, Adjust priority, Set pickup time, and Delete](../../images/03-row-menu.png)

## Cancel hold

After a human cancels a running run, the SPEC enters the **cancel-hold state** and is not rescheduled immediately; STATE records a marker saying "someone meant to stop this", and the status itself does not change.

- **Intentional waiting, not a failure**: daemon restart fallback, orphan cleanup, redispatch scans, and the admin patrol all skip SPECs in the hold state; they neither reset nor redispatch them, do not increment the re-verification count, and do not judge them stuck for standing still.
- **Parallel to freeze**: cancel hold and freeze are independent markers that do not read or write each other; when a terminate action is executed on a frozen SPEC, the cancel-hold marker is cleared first.
- **The only way out is an explicit reset**: the "Resume" action on the SPEC row in the Dashboard, see the [Dashboard handbook](../guides/08-dashboard.md), is the proper exit from the hold state. It first decides whether the implementation branch can be retained; if so it continues on the retained branch, zeroes the related counters, and wakes dispatch immediately, otherwise it degrades to an ordinary redispatch. Calling it on a SPEC in a terminal state, that is, `done` or `pushed`, or on a frozen SPEC or one not in the hold state, is rejected outright with nothing changed.

For persistence and recovery details, see [Persistence and recovery respect of cancel hold](../../../../spec/knowledge/domains/recovery-continuity/cancel-holdstate-durability.md) and [The Resume action for cancelled SPECs](../../../../spec/knowledge/domains/recovery-continuity/cancelled-spec-resume.md).

## The two meanings of blocked

`blocked` is the only "waiting for a human" state, but the stalls it carries belong to two different things, freeze and block, with entirely different meanings. Every time `blocked` is written, the stall is explicitly classified into one of the rows below, and no bare blocked that is neither is produced; newly added stall types classify themselves by the same criterion.

| Class | Marker | Criterion (can admin fix it automatically) | What you see / who handles it | Common stalls |
|------|------|------------------------------|--------------------------|------------|
| **Frozen for a human** | `frozen: true` + human escalation alert | No: it needs you there to decide (change the plan, withdraw the SPEC, judge whether another run is worth it, change the configuration) | The Dashboard renders the "Frozen" tag and a human escalation alert notifies you; the admin patrol skips frozen items and does not wake the administrator | Rejected review, review attempts exhausted, budget exhausted, missing content, environment blocked ≥2 rounds, restart re-verification over the limit |
| **Blocked, waiting for admin** | `frozen` not written | Yes: admin can fix it automatically (change the environment, draft the contract, clean up git state) | The Dashboard renders the "Blocked" tag; the admin patrol wakes the administrator to step in after a timeout | merge-back circuit breaker, missing contract, single-round environment block, deliverable guard final review |

**The criterion is unique**: for a given kind of stall, look at whether the admin agent has an actionable lever for it. With no lever, it is classified as frozen for a human, that is, `frozen=true` plus a human escalation alert, the two written as a pair and never separated; with a lever, it is classified as blocked waiting for admin, and frozen is not written. The criterion does not depend on the wording; it only looks at where the lever lives.

**Written as a pair**: the frozen-for-human status, the freeze marker, the error text, and the human escalation alert are written in one go through a unified entry; freeze and alert are generated as a pair, and a silent freeze that does not notify never occurs. Blocking sites do not write frozen and leave the intervention to the admin patrol.

### Recovering from review-related freezes: unfreeze rather than re_review

When a SPEC is frozen because the review was rejected or did not complete, error records that the original status was `reviewing`. After a human revises the plan, unfreeze it directly in the Dashboard: the framework parses "original status reviewing", restores it to `reviewing`, and automatically dispatches the review again; the review's run records were cleared at freeze time, so the redispatch has no residue. **The "Re-review" entry stays rejected for frozen SPECs**; a review freeze can only go through unfreeze, and re-review does not apply to frozen entries; only unfrozen historical review-blocked entries can still use "Re-review". For details and the decision rules, see [Review verdict consumption and interrupted recovery](../../../../spec/knowledge/domains/spec-lifecycle/spec-review-recovery.md).

> For where alerts are stored, how they are tiered, and how they close automatically, see [Governance and safeguards](../guides/07-governance-safeguards.md#alert-system-escalating-to-humans-when-self-healing-cannot-cover-it): alerts for frozen-for-human (severity major and above) enter the human to-do queue, and close automatically when the SPEC is unfrozen and leaves `blocked`.

## Daemon restart recovery

When a SPEC is in an interrupted state, that is, `implementing`, `testing`, or `reviewing`, a daemon restart rolls it back automatically by status:

- `implementing` → `ready`: stale run fields are cleared and the retry counter is reset, and the SPEC re-enters the scheduling pool; when a branch can be retained, work continues on the retained branch;
- `testing` → `implemented`: only the test run is cleared and the implementation branch record is kept, and the verification pipeline is entered afresh; if the restart re-verification count exceeds the budget, the SPEC is frozen for a human;
- `reviewing` → `drafted`: the review run references and the attempt counter are cleared, and the SPEC re-enters the promotion chain.

This is by design, not data loss. A SPEC in an interrupted state had not finished this round's run anyway, and leaving it standing would only jam the scheduler.

**Continuing on the retained branch vs. wiping and rebuilding**: when `implementing` is interrupted, if there are unmerged commits relative to the trunk, the framework retains this round's implementation branch and marks it for resumed continuation, and work continues in the retained branch's worktree rather than being dispatched from scratch; only when it is confirmed that there are zero commits, the branch is missing, or the worktree is unavailable does it wipe and rebuild, leaving a record in the logs and alerts. Finding the branch falls back in order: first the `branch` recorded in STATE, then a factual lookup of the registered worktree, and finally an enumeration of the git branch namespace. For details, see [Recovery branch anchor](../../../../spec/knowledge/domains/recovery-continuity/recovery-branch-anchor.md) and the [Recovery continuity capability domain](../../../../spec/knowledge/domains/recovery-continuity/_domain.md).

**Resumed continuation for the fast-track lane**: a SPEC with `mode: fast-track` also goes through the same retained-continuation logic on restart recovery, continuing in the retained branch's worktree from the first unchecked item in tasks.md, creating no new branch and redoing no existing work; when the worktree is unavailable it degrades to an ordinary fresh dispatch and leaves an alert. For details, see [fast-track recovery continuation](../../../../spec/knowledge/domains/recovery-continuity/fasttrack-recovery-resume.md).

**repair finished, awaiting re-merge**: while the repair lane is running the status stays `implementing`; after a successful fix and before the re-merge into the main tree, a "pending re-merge" marker is written and the branch recorded. When the daemon restarts and sees this marker, it completes the merge directly and advances to `implemented`, without dispatching the implementer again and without going through the `ready` window; if the re-merge fails, it clears the marker and falls back to the retained-branch continuation path, letting the next run's normal merge-back handle the conflict or trip the circuit breaker. For details, see [merge-back in-place repair](../../../../spec/knowledge/domains/worktree-vc/mergeback-inplace-repair.md).

**Recovering a review freeze**: the human recovery for a review freeze is to revise the plan and unfreeze; after unfreezing it automatically returns to `reviewing` for a re-review; only an unfrozen historical review-blocked SPEC goes through "Re-review". For details, see [Review verdict consumption and interrupted recovery](../../../../spec/knowledge/domains/spec-lifecycle/spec-review-recovery.md).

## Gate verdicts

After the verification pipeline finishes, the gate judge (planner-judge) makes two rulings in turn.

1. **Application reachability gate**: when the instance under test is unreachable and every scenario failed, it does not rule a pass, to prevent stale artifacts from being passed off;
2. **Verification report gate**: when the report is missing or lacks scenario results, it blocks the advance to `bug-found`, to prevent a cascade of false failures.

> The gate cannot be bypassed directly from the CLI or the Dashboard. The `verified → testing` rollback is invoked only by the gate itself.

## STATE.md and the timeline

Each SPEC's status field, priority, creation and update times, run references, error, and so on are recorded in the project's `.fenix/STATE.md`; for the format, see the [Files and data map](../reference/10-artifacts.md). The timeline can be viewed in two places: the "Auto-Ops Records" tab in the Dashboard shows the Administrator activity timeline, and `/fenix-process <name>` shows the timeline of a single SPEC.

## State change events and Hooks

Every SPEC status change, including cross-process writes such as Dashboard dispositions and manual freezes, publishes a state change event within 5 seconds. The event type is the target status, 11 in total, plus the project-level pseudo-event `all-done`, published when every SPEC has reached a terminal state. You can subscribe to these events with a hook and run actions automatically when a SPEC enters a given status, for example restarting the daemon or dashboard, git commit and push, webhook notifications, or any shell command. Subscriptions come in two levels, global and per SPEC, and are configured in the `hooks` section of `.fenix/config.yaml`, with hot reload taking effect within 30 seconds; for the full configuration see the [Configuration reference](../reference/09-config.md#hooks), for the entry point see the [Dashboard handbook](../guides/08-dashboard.md), and for the execution audit see the [Files and data map](../reference/10-artifacts.md). For the event semantics of each action, see [SPEC event hooks](../../../../spec/knowledge/domains/spec-lifecycle/spec-event-hooks.md).

> Do not change SPEC status inside a hook action; the status change publishes another event and forms a self-triggering loop. The framework applies no circuit breaker to hooks; only the audit and alerts can expose the problem afterwards.

## Related documents

- [How it works](02-concepts.md) — The loop, modes, and the decisions you make
- [Verification system](../guides/05-verification.md) — The verification pipeline and gate verdicts in detail
- [Governance and safeguards](../guides/07-governance-safeguards.md) — Budget and circuit breaker rules, human recovery
- [Troubleshooting](../runbooks/12-faq.md) — What to do when a SPEC is stuck
- [Get help](../runbooks/27-get-help.md) — How to ask for help when self-diagnosis does not solve it
