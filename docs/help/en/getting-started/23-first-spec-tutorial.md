# First SPEC tutorial

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page uses the fictional app Team Bookmark Wall as an example and walks through the complete flow of a first SPEC, from submitting the requirement to approving the push. Each step gives the command to type, the questions the agent may ask, the files that get generated, and what you should see in the Dashboard afterwards; your actual project and output will differ.

## Sample goal

Team Bookmark Wall is a small fictional intranet app: members submit links with a title and tags, the list can be filtered by tag, and duplicate links are rejected. It has both a page and an HTTP API, and its size is just right for a single fast-track SPEC. This tutorial assumes your project already has a startable page and API skeleton, or an equivalent small feature of the same size, and that `.fenix/verify.yaml` is already written.

![The page you end up with: submission form, tag filter, and bookmark list (English UI)](../../images/01-app-wall.png)

## Prerequisites

- You have completed [Quick install](22-install-quick.md) and `/fenix-status` prints output normally.
- The project is a git repository with at least one initial commit; `.fenix/` is initialized, that is, `/fenix-setup` has been run.
- `.fenix/verify.yaml` can declare how to build and start the instance under test and when it counts as ready; for how to write it, see the [Verification system](../guides/05-verification.md).
- Open Claude Code in the project directory. Expect roughly 15–30 minutes; model response speed, verification rounds, and your own confirmation pace can move this up or down.

## Step 1 Submit the requirement

Type the following command in the prompt box.

```text
/fenix-new Build the Team Bookmark Wall: members submit links (title + tags), the list filters by tag, duplicate links are rejected, and both the page and the HTTP API are needed
```

You will see that the agent does not write code right away; it first clarifies the details, then recommends an execution mode. Here is a sample exchange.

```text
Agent: Three things to confirm before drafting. Please answer in turn:
1. Can only one tag be selected, or several?
2. Is a duplicate link judged by the full URL, or after ignoring the scheme and the trailing slash?
3. Are submissions shown immediately, or do they need review?

You: One tag only; dedupe by full URL; show submissions immediately.

Agent: This requirement is concentrated in the Bookmark Wall module. About 3 verification scenarios are expected (web filter page, api submit, api duplicate rejection). I suggest fast-track mode, which is faster and cheaper in a single run; the full standard loop is also an option. Which do you choose?

You: fast-track.
```

> The agent's questions and output are abbreviated; the wording in your session will differ.

## Step 2 Confirm the plan

Type the following confirmation in the prompt box.

```text
Confirmed. Generate the SPEC with the answers above and fast-track mode.
```

You will see the agent generate the requirement background, the detailed design, and the task list in turn, writing them into `spec/changes/<name>/`, which in the example is called `team-bookmark-wall`, and register the SPEC in `.fenix/STATE.md` with the status `drafted` first. The example is small, so it usually meets the conditions for skipping plan review and goes straight to `ready`; if you see it stop at `reviewing` first, that is the plan review doing its job, and it moves to `ready` automatically once the review passes, with no extra action from you.

## Step 3 Wait for implementation and verification

This step needs no input from you; while waiting, you can run the following command at any time to see progress.

![The ledger row while implementation is in progress: status implementing, task progress bar, and timer](../../images/01-ledger-running.png)

```text
/fenix-status
```

You will see the SPEC advance through `ready → implementing → implemented → testing → verified → done`. In the example, Team Bookmark Wall is implemented and verified by a single fast-track run: filtering the page by tag goes through the web scenario, and submitting and deduping go through the api scenarios of the HTTP endpoints. You can also open the project details in the Dashboard, click the SPEC in the "Feature dev" list, and look at the "Run timeline" and "Scenario results" tabs.

## Step 4 Check progress and artifacts

Type the following command in the prompt box to check progress and artifacts.

![Top of the SPEC detail page: task list and quality gates](../../images/01-spec-detail-tasks.png)

![Run timeline tab: the timeline from Draft to Ready and the Dev Agent run through to a passed verification](../../images/01-spec-timeline.png)

```text
/fenix-process team-bookmark-wall
```

You will see every task in `tasks.md` checked, the timeline showing the implementation and verification process, and every scenario in the verification report passed. The example project is left with these files.

```text
spec/changes/team-bookmark-wall/
├── proposal.md          # Requirement background
├── design.md            # Detailed design
├── tasks.md             # Task list (- [x] progress)
├── .spec.yaml           # Metadata (mode, etc.)
├── specs/bookmark-wall/spec.md   # Capability spec
└── verification-report.md        # Human-readable report after a passed verification
.fenix/verify-progress/team-bookmark-wall/
├── report.json          # Structured verification results
├── test_scenarios.json  # Frozen list of verification scenarios
└── screenshots/         # Evidence for web scenarios (response bodies for api)
```

## Step 5 Approve and push

Type the following command in the prompt box to enter approval.

```text
/fenix-approve
```

You will see the command show the implementation diff and wait for your confirmation. Once confirmed, the code is pushed to the remote repository and the SPEC enters the terminal state `pushed`; if you do not want to push yet, simply do not confirm, and the SPEC stays at `done`. If the repository has no remote configured, the push fails; run `git remote add origin <url>` first and try again.

## Expected results

- `/fenix-status` shows the daemon running and the Team Bookmark Wall SPEC at `pushed`, or at `done` if approval was deferred.
- `spec/changes/team-bookmark-wall/` has every file, and every task in `tasks.md` is checked.
- The SPEC is visible in the Dashboard's project details; the timeline has implementation and verification nodes, "Scenario results" are all passed, "Test screenshots" is empty, and the "Verification report" in the document dialog is readable.
- `.fenix/verify-progress/team-bookmark-wall/` contains `report.json` and `test_scenarios.json`.
- After you confirm the push, the commit is visible in the remote repository.

![The ledger row once finished: Done tag, 8/8 tasks, 12/12 scenarios passed, and total elapsed time](../../images/01-ledger-done.png)

![Scenario results tab: web and api scenarios passing one by one](../../images/01-spec-scenarios.png)

## How your output may differ

Your output will differ from the example. The SPEC name, document contents, number of scenarios, and conversation wording all vary with the requirement and the project; what is shown above is just the typical shape of the Team Bookmark Wall example. Model response speed, verification rounds, and your confirmation pace also affect the time; when things go smoothly it takes about 15–30 minutes. To understand the principles behind these steps, continue with [Core concepts](02-concepts.md) and [Lifecycle](03-lifecycle.md); when you hit a snag, check the [FAQ](../runbooks/12-faq.md).
