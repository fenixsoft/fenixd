# How it works

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page explains how Fenix takes a requirement from idea all the way to push, compares the routes by execution mode so you can pick the right one, and lists the decisions that are still yours alone. The examples throughout this documentation set use a fictional app called Team Bookmark Wall: members submit links, titles, and tags on an intranet page, the list filters by tag, and duplicate links are rejected.

## The four-step loop

![The Fenix loop and send-back loop: the entry tags across the top are an idea, a SPEC, a worktree, and a report; the main flow passes through the requirement and design stages, then implementation and verification, and reaches the push node, where the push is approved by a human through /fenix-approve; when verification fails, the send-back loop returns to implementation; the artifact strip along the bottom lists the proposal/design/tasks of each stage, the implementation branch, and the verification report.](../../diagrams/en/loop-four-steps.svg)

All you do is hand the requirement to `/fenix-new`; the framework relays the remaining stages: the **requirement** stage clarifies the one-liner into proposal, design, and tasks.md; the **design** stage settles the plan and the acceptance method, and when a UI is involved you can produce a prototype for confirmation first; the **implementation** stage writes code in an isolated worktree and merges it back into the main tree; the **verification** stage starts the instance under test, runs the scenarios one by one, and lets the gate deliver a verdict. When everything passes, the SPEC stops at `done` and waits for you to approve the push with `/fenix-approve`; whenever a stage finds a defect, the SPEC goes back along the send-back loop to implementation for a redo.

Take Team Bookmark Wall as an example: the sentence "add tag filtering to the Bookmark Wall" goes through every stage. First the filter interaction and acceptance criteria are clarified, then the API and the page are implemented, and finally the verification scenarios prove that filtering by tag really works.

Day-to-day scheduling wakes on file changes and usually responds within seconds; a fallback full scan prevents missed events. For the scheduling cadence and measured cost, see [Scheduling and governance rules](../guides/07-governance-safeguards.md#scheduling-cadence-when-a-spec-wakes-up).

## Choosing a route by mode

The [route table in the README](../README.md#choosing-a-route) routes you by the input you have in hand; this section compares by execution mode to help you confirm which tier to choose when filing a SPEC. When `/fenix-new` evaluates complexity it looks at the blast radius, the number of modules, UI and data migration, and the expected number of verification scenarios, then gives a mode recommendation and writes it into the SPEC's `mode` field; when nothing is written, `full` is assumed. You can also specify `--fast-track` or `--full` explicitly.

| Mode | When to choose it | What the framework does | Cost and time |
|------|--------------|--------------|----------------|
| `full` (standard loop) | Spans modules, has UI or data migration, has many verification scenarios, or you want the fallback of independent verification | Implementation, verification, and verdict are dispatched in separate stages: implementer writes the code, verifier runs the scenarios, planner-judge delivers the verdict; failures are sent back automatically for a fix | Multiple Agent calls; higher time and cost |
| `fast-track` (lightweight lane) | A single-point small change, at most 1 module, no UI or data migration, at most 3 expected verification scenarios | Merges implementation and verification into one Agent call, saving the separate verifier call | One Agent call; faster and cheaper |

A failed fast-track run does not fall back to full mode: recovery and re-entry still take the fast-track wrap-up path. When in doubt, `full` is never wrong; for the cost magnitudes of full and fast-track, see [Cost and budgets](../guides/26-cost-and-budgets.md).

## Human decision points

The framework automates most of the loop, but the following are still yours to decide. You only run into each of them at the corresponding moment.

![The Change status dialog opened from a ledger row's "Change status" menu: both human entry points, push approval and archiving, are here](../../images/03-change-status-modal.png)

![A SPEC pending activation carries the Pending activation tag in the list and is not dispatched until activated](../../images/03-ledger-pending-activation.png)

| Decision | When it comes up | Action |
|------|----------|------|
| approve | When the SPEC reaches `done`, verification has passed, and it waits for you to let it through | Run `/fenix-approve` to review the changes and push; with `gates.approve_mode` set to `auto`, the push happens automatically |
| Promotion in manual mode | When you want the draft to stop at `drafted` so someone reads it before it goes through | Set `gates.promote_mode` to `manual`, then click "Promote to ready" in the Dashboard or run `python3 bin/fenix_cli.py promote <spec>` |
| Freeze and unfreeze | When you want to stop every Agent running under a SPEC right now and still be able to continue in place later | Freeze it in the Dashboard; unfreeze once the problem is handled, and the framework restores the pre-freeze state and clears the error |
| Reflow | When the SPEC is stuck at `verified` because tasks.md still has unchecked tasks | Confirm reflow in the Dashboard's "Change status" dialog, or run `python3 bin/fenix_cli.py reflow <spec>`, to reset it to `ready` and dispatch implementation again |
| Resume | When the SPEC is in the cancel-hold state after you manually cancelled a run | Click "Resume" on the SPEC row in the Dashboard; if there is a retained branch the work continues from it, otherwise it is rescheduled as a fresh dispatch |
| Handling alerts | When an escalation alert appears in the Dashboard banner or on the Ops page | You decide whether it is an environment, configuration, or plan problem; after handling it, click "Mark handled" in the human alert view; the related alerts close automatically when the SPEC is unfrozen or reaches a terminal state |
| Accepting evo suggestions | When the daily self-review produces `evo-*` improvement suggestions | Click "Accept" or "Reject" in the "Improvement candidates" table on the Config page; accepting generates a same-origin SPEC that enters the pipeline, and with the "Allow framework self-improvement" switch on they are accepted automatically |

## Execution modes compared

![Swimlane comparison of full mode and fast-track mode: the full-mode lane passes through implementation, verification, and verdict as three Agent calls, suited to requirements that span modules, involve UI or data migration, or have many verification scenarios; the fast-track lane merges implementation and verification into one call, suited to single-point small changes with no UI or data migration and at most 3 verification scenarios; the warning tag on the right states that there is no fallback on failure, that is, a failed fast-track run still takes the fast-track wrap-up path and never switches to full mode.](../../diagrams/en/full-vs-fast-track.svg)

Full mode splits implementation, verification, and verdict into three separate calls: the implementer writes code in an isolated worktree, the verifier starts the instance under test, runs the scenarios, and produces a report, and the planner-judge decides pass or send-back from the report. fast-track merges implementation and verification into one call, saving the independent verification round and part of the worktree overhead, with lower token consumption; the price is no independent verifier as a fallback, so it only suits requirements with a small blast radius and simple verification.

After a SPEC is filed, the daemon routes it between full and fast-track by the SPEC's `mode` field. Whether a plan review is still required before the draft is promoted is covered in the `drafted` and `reviewing` sections of [Lifecycle and state machine](03-lifecycle.md).

## Agent groups at a glance

Fenix has 14 kinds of Agent in four groups by responsibility. You will see traces of their work in different places in the Dashboard:

| Group | Roles | What they are responsible for |
|----|------|----------|
| Execution | implementer, fast-track, verifier | Write code in worktrees, run tests, and deliver the implementation or verification result |
| Review | planner-plan, planner-judge, spec-review, code-review, dispute-judge | Review the plan before implementation, deliver a pass or fail verdict after verification, and give independent judgment in disputes and code reviews |
| Guard | administrator, arbiter, repair, code-fix | Diagnose predicaments, arbitrate escalations, fix merge conflicts, and fix code review findings in batches |
| Evolution | self-review, evolution | Run scheduled self-reviews, find improvements, and generate `evo-*` suggestions |

![Agent topology: 14 kinds of Agent in four groups organized around the central STATE file; the execution group contains implementer, fast-track, and verifier; the review group contains planner-plan, planner-judge, spec-review, code-review, and dispute-judge; the guard group contains administrator, arbiter, repair, and code-fix; the evolution group contains self-review and evolution; the PM Engine is highlighted as the scheduling hub and dispatches tasks to each group, and the groups read and write STATE through dashed edges.](../../diagrams/en/agent-topology.svg)

For what each kind of Agent reads and produces, where to see it in the Dashboard, and what to do when it is stuck, see [Meet the agents](25-meet-the-agents.md).

## Worktree isolation

Every implementer, verifier, or repair run works in its own git worktree. Isolation is useful because several SPECs running in parallel each change their own working copy without cross-contaminating one another; the worktree is cleaned up automatically when the run ends, leaving no stray directories; and once the code is done it is merged back into the main branch through merge-back. When there is no retained work to continue from, a worktree is created from the trunk; after an interruption or failure, if there are already unmerged commits, the framework continues on the original branch where possible. For the related configuration keys and default behavior, see [Configuration reference · worktree](../reference/09-config.md#worktree).

## LLM Provider isolation

Within one daemon, different Agent roles can be bound to different model channels (Providers): the implementer and the reviewer can use different accounts. Once bound, when the framework dispatches that role it prepares a separate configuration root for it, so it runs in an environment fully isolated from your everyday sessions, with its own account, quota, and failure domain, none of which affect the others.

Isolation cannot be achieved by simply overriding process environment variables: the claude CLI's user-level settings take precedence over process environment variables, so merely injecting the gateway address would be silently overridden by your own configuration and the binding would have no effect. The framework therefore switches the entire configuration root, bypassing user settings at the root. The price is that session data is isolated along with the configuration root: skills and plugins remain globally shared, but session history and task data are kept per Provider and cannot be continued across Providers; the availability of some tool families also depends on the network path. Roles without a bound Provider stay as they are and use your default channel. For the configuration keys, the Provider entry schema, and the isolation directory layout with the shared and isolated boundaries, see [Configuration reference · llm](../reference/09-config.md#llm).

## Multi-project support

The Dashboard can monitor several Fenix Harness projects at the same time. Each project has its own `.fenix/config.yaml` and its own independently running daemon, with no interference between them; the Dashboard aggregates them into one interface, so status, alerts, and progress across projects are visible at a glance. For how projects are registered, started, and switched, see the [Dashboard handbook](../guides/08-dashboard.md); for how each project's configuration is merged and takes effect, see the [Configuration reference](../reference/09-config.md).

## Glossary

| Term | One-line explanation |
|------|-----------|
| **SPEC** | A SPEC is a specification that puts the requirement background, design, acceptance, and task list together; for example, the "filter by tag" requirement for Team Bookmark Wall generates a `spec/changes/bookmark-tag-filter/` directory. |
| **STATE.md** | `.fenix/STATE.md` is the file that records the current status and metadata of every SPEC; for example, open it and you can see that the Team Bookmark Wall SPEC is in `implementing`. |
| **worktree** | A worktree is the independent working copy that git provides for the implementation run of a single SPEC; for example, when two SPECs are being implemented at the same time, each changes code in its own directory and the branches do not interfere. |
| **verify.yaml** | `verify.yaml` is the project-level verification contract that declares how to build, start, and access the instance under test; for example, Team Bookmark Wall declares in it that the local service is started and the bookmark list page is opened. |
| **Scenario kind** | The scenario kind says whether a verification scenario is a page (`web`), an HTTP endpoint (`api`), or a command with on-disk output (`cli`); for example, submitting a bookmark is an `api` scenario and the list filter page is a `web` scenario. |
| **Gate** | The gate is the step after verification where planner-judge decides pass or fail; for example, the SPEC only moves on to `verified` when every scenario is green and the report is complete. |
| **Circuit breaker** | The circuit breaker is the mechanism that stops automatic redispatch and hands over to a human once the budget is exhausted or consecutive failures reach the threshold; for example, once a SPEC has used up its implementation attempts it stops at `blocked` and raises an alert. |
| **Provider isolation** | Provider isolation is the practice of binding different model channels by role and running the Agents in isolated configuration roots; for example, the implementer uses one account and the reviewer another, so quotas and failure domains do not affect each other. |
| **Predicament signal** | A predicament signal is an abnormal state detected by Admin Monitor; for example, a SPEC stuck at `blocked`, a flapping implementation, or repeated merge failures all produce signals. |
| **BASE_URL rule** | The BASE_URL rule requires that URLs in verification scenarios are always rewritten to the address of the current instance under test; for example, scenarios never hard-code a fixed port, and the framework points them at the newly started instance. |
| **Cancel hold** | Cancel hold is the state a SPEC stops in after a human cancels a running run; for example, after you cancel an implementation the SPEC stays in its previous status until you click "Resume" in the Dashboard. |
| **Reflow** | Reflow is the action of resetting a SPEC that is stuck at `verified` because of unchecked tasks back to `ready` so that implementation is dispatched again; for example, once you confirm the remaining tasks really were not done, you run reflow in the Dashboard's Change status dialog. |

## Related documents

- [Quick overview](01-quick-start.md) — The end-to-end flow in practice
- [Lifecycle and state machine](03-lifecycle.md) — The detailed transition rules of the 11 states
- [First SPEC tutorial](23-first-spec-tutorial.md) — Walk through the complete flow with Team Bookmark Wall
- [Meet the agents](25-meet-the-agents.md) — The four-part card for every kind of Agent
- [Design rationale](24-why-fenix-works-this-way.md) — The reasoning behind the design choices
- [Verification system](../guides/05-verification.md) — The verification pipeline and the verify.yaml contract
- [Scheduling and governance rules](../guides/07-governance-safeguards.md) — Budget and circuit breaker rules, alert tiers
- [Cost and budgets](../guides/26-cost-and-budgets.md) — Cost magnitudes and budget settings
