# Quick overview

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page walks through Fenix's complete loop, from submitting a requirement to pushing, in about 5 minutes. Day to day you only need `/fenix-new` to create requirements and `/fenix-approve` to approve pushes; the design, implementation, and verification in between are all handled automatically by the daemon. This page also tells you where to confirm progress at each stage.

## Prerequisites

If this machine does not have Fenix Harness yet, complete [Quick install](22-install-quick.md) first and confirm that `/fenix-status` works. For the full dependency list, Windows service setup, the dsh channel, and other scenarios beyond a quick install, see `docs/install.md` in the repository. That is the complete deployment manual for the agent deploying on your behalf and for operators, and it is not part of the help center. After installing, run `/fenix-setup` once in the project to start the resident daemon; from then on you only need `/fenix-new` and `/fenix-approve`.

## Step overview

The `/fenix-*` commands in the steps below are typed into the Claude Code prompt box, not a terminal.

### 1. Initialize (/fenix-setup)

```text
/fenix-setup
```

The command first checks that the dependencies are ready, then creates the `.fenix/` runtime directory structure, generates the project configuration `.fenix/config.yaml`, and finally starts the Fenix Harness daemon. If the project has not been initialized yet, it runs fenix-init automatically to generate the complete project skeleton, so there is no separate initialization command to run. Once started, the daemon stays in the background, and from then on it drives the scheduling and Agent runs of every SPEC.

### 2. Create a requirement (/fenix-new)

```text
/fenix-new Build a user authentication feature
```

This command turns a one-sentence natural-language idea into a complete SPEC. The framework first clarifies the requirement with you, then generates the proposal, design, and tasks.md in turn, covering the requirement background, the detailed design, and the task list, and writes them into the `spec/changes/<name>/` directory; the SPEC status becomes `drafted` at the same time.

### 3. Submitted and ready

Once the design is confirmed, the SPEC automatically moves to `ready` and enters the scheduling pool to await dispatch. During this time you can open the Dashboard at any moment to check its status; if the service is not running, run `/fenix-dashboard` first, see the [Dashboard handbook](../guides/08-dashboard.md).

### 4. Automatic loop

From here on, no human involvement is needed. The daemon dispatches the SPECs in the pool by priority: first the **implementer** writes code in an isolated worktree, then the **verifier** starts the instance under test, runs the verification scenarios, and produces a report, and finally the **planner-judge** (gate judge) decides from the report whether verification passed. On a pass the SPEC moves on; when defects are found, it is sent back automatically for a fix. You can follow progress in real time on the Dashboard "Overview" page, or run `/fenix-status` for a status summary.

### 5. Approve and push (/fenix-approve)

Once the SPEC reaches `done`, you have arrived at the only human gate in the whole flow. Run this in the prompt box:

```text
/fenix-approve
```

The command shows the implementation diff for you to review; once you confirm, it pushes to the remote repository, the SPEC enters the terminal state `pushed`, and its lifecycle ends.

## Flow overview

![The Fenix loop and send-back loop: four entry tags across the top, an idea, a SPEC, a worktree, and a report, each pointing to one of the requirement, design, implementation, and verification stages; when verification finds a defect, the send-back loop returns to implementation, and once verification passes the flow reaches the push node, which highlights the only human gate, /fenix-approve; the artifact strip along the bottom lists proposal/design/tasks from the requirement stage, the branch from the implementation stage, and the report from the verification stage.](../../diagrams/en/loop-four-steps.svg)

![What an in-progress SPEC looks like in the project ledger: status tag, fast-track mode, task progress bar, and elapsed time](../../images/01-ledger-running.png)

## Tracking progress

Once the flow is running, the observation windows are listed below in increasing order of detail. Here is how to reach each one.

![Top of the SPEC detail page: project information, task checklist progress, and the quality gates card](../../images/01-spec-detail-tasks.png)

- **Status summary**: `/fenix-status` gives a one-line summary plus a status table of all SPECs
- **SPEC details**: `/fenix-process <spec-name>` shows tasks.md progress, run records, and verification reports
- **Dashboard**: `http://localhost:8787` → project list → click a SPEC name to see its details

## Related documents

- [Quick install](22-install-quick.md) — Install the framework and confirm `/fenix-status` works
- [Core concepts and architecture](02-concepts.md) — Understand how the loop works and the Agent roles
- [Lifecycle and state machine](03-lifecycle.md) — The full picture of the 11 states
- [Dashboard handbook](../guides/08-dashboard.md) — Working with the graphical interface
