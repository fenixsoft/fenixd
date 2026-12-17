# Post-delivery maintenance

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

After a SPEC is pushed, a few more steps remain: archiving, knowledge backfill, and a retrospective. This page explains what `/fenix-archive` does and how to submit candidate entries, which metrics to look at in the retrospective, and how to turn `evo-*` suggestions into formal SPECs.

## Archive

Once a SPEC reaches `pushed`, its directory is still in the active workspace at `spec/changes/<name>/`. Archiving moves it into history and at the same time triggers the knowledge distillation that follows:

![Archived SPECs in the Archived view, with the status kept as Pushed](../../images/35-archived.png)

```text
/fenix-archive
```

The command moves `spec/changes/<name>/` to `spec/archive/YYYY-MM-DD-<name>/`, commits the archived artifacts to git automatically, migrates the SPEC from `.fenix/STATE.md` out to `.fenix/STATE.archive.md`, and finally prints the archived directory location. Taking the first SPEC of the team bookmark wall as an example, after archiving you will see `spec/archive/2026-12-16-bookmark-tag-filter/`.

You can also use the "Archive" action on the SPEC row in the Dashboard, which goes through the same path. Archiving soon after pushing is recommended. The active list stays clean, and with the knowledge source of truth on by default, archiving registers a distillation and dispatches the distillation task automatically; it reads this set of proposal / design / tasks and distills the rules still in force into the matching capability pages. The archive is one-time history; the knowledge pages carry the rules in force now.

## Knowledge backfill

Besides archive distillation, reusable conclusions you reach in interactive sessions, troubleshooting, or project discussions can be submitted on your own initiative to the candidate area `spec/knowledge/_inbox/`. What is worth submitting are business rules and decision criteria that hold stably across requirements, as well as environment facts and project trade-offs; write the conclusion as "what is the case now", not "what was changed before"; do not submit one-off troubleshooting processes, nor the raw logs or retired designs of the moment. An entry is free-format Markdown with no fixed schema required; explaining the background, conclusion, and evidence clearly is enough. When the directory does not exist yet, hold off and do not create it yourself.

Here is an example candidate entry for the team bookmark wall; the file name could be `spec/knowledge/_inbox/bookmark-duplicate-rule.md`:

```markdown
# Bookmark duplicate link rule

Background: when a member submits a link, duplicate links are rejected, but the criterion for "duplicate" is scattered across the page prompt and the API validation.

Current rule: a submitted link is judged duplicate and rejected when it is identical to any existing link after trimming leading and trailing whitespace; no case or protocol normalization.

Evidence: the submission page and the API of the team bookmark wall compare character by character after trimming leading and trailing whitespace; the verification scenarios cover both the same-whitespace and different-case cases.
```

In the next distillation batch, candidate entries are folded one by one into the related capability pages or into new capability pages; after a successful fold the entry is moved into `spec/knowledge/_inbox/done/` to keep the original, and the source record of the capability page points to it. A failed fold stays where it is and waits for the next round to retry. When the backlog reaches 10 entries or the oldest entry has waited 7 days, the project's "Project knowledge" tab in the Dashboard shows the backlog count and the age of the oldest entry. For the complete mechanism see [Knowledge source of truth](../reference/14-knowledge-atlas.md).

## Retrospective metrics

Spending a few minutes on a retrospective after the push pays off more than guessing in the next round. The metrics below can all be seen directly in the Dashboard, the timeline, or the verification report:

| Metric | Where to look | What it tells you |
|------|--------|--------------|
| Total duration and per-stage durations | The SPEC detail timeline, `total_duration` in `.fenix/STATE.md`, `/fenix-process <spec-name>` | Whether the time went into clarification, implementation, verification, or approval; which stage kept rerunning |
| Send-back rounds and first-pass rate | The count of `bug-found` → re-verification on the SPEC timeline, the verification report | Whether the acceptance criteria are decidable, whether the implementation deviated from the design, and whether there are defects that could not be fixed after repeated attempts |
| token consumption and budget alerts | The Dashboard token panel and SPEC details; the three-tier budget alerts (`agents.token_budget_millions` and so on) | Which SPEC or agent type is the most expensive; whether you are close to the 80% reminder or the 100% escalation alert |
| Verification evidence and failure attribution | The verification report, web screenshots, and api responses under `.fenix/verify-progress/<spec>/` | Whether a failure is a product defect, a test scenario problem, or an environment problem; whether there are false failures or the same failure repeating across rounds |
| Blocks, alerts, and human intervention | The Dashboard "Ops records", `blocked` and the alert reasons in the SPEC details | Whether merge conflicts, environment blocks, freezes, or alerts keep recurring; which operations should have been automatic but were escalated to a human |
| Regression tests and code review | The "Test regression" and "Code review" facets of the project page | Whether the full regression has failures, errors, timeouts, or long-running cases; whether the code review ledger has unhandled entries |
| Knowledge distillation and backlog | The "Project knowledge" tab of the project page, `.fenix/STATE.archive.md`, the candidate area backlog count | Whether archive distillation completed, whether new rules landed, and whether candidate entries keep piling up |

In the retrospective, focus on trends rather than any single number. If a certain failure appears several times in a row, the verification rounds are noticeably high, or the same kind of alert keeps escalating to a human, it is worth submitting the conclusion to `spec/knowledge/_inbox/` or feeding it into the next round of project proposals as an improvement suggestion. For the troubleshooting entry point of repeatedly failing verification see [Troubleshooting](../runbooks/12-faq.md).

## Proposing a project from an evo suggestion

The daily self-review analyzes the project and organizes reusable improvements into improvement candidates; entries judged worth a project get a SPEC draft with the `evo-` prefix and wait for you to decide whether to propose the project.

Below the "Self-Evolution" tab of the Dashboard Settings page there is an "Improvement candidates" table with one row per suggestion, carrying the project, date, and category, the problem description and the assessment conclusion, plus a status and actions. Statuses include Pending decision, No project needed, and Draft generation failed; after manual handling they are Accepted or Rejected, after automatic handling Auto-accepted, and there is also Acceptance failed. Each row has the following actions:

| Action | Effect |
|------|------|
| View analysis conclusion | Read the full assessment conclusion in the drawer, including the verdict and evidence |
| View SPEC draft | Switch between the four kinds of draft documents: proposal, design, tasks, and spec |
| Accept | After a second confirmation the draft becomes a formal SPEC under `spec/changes/evo-<slug>/`; at confirmation you can choose the execution timing, for example scheduling immediately, or setting it to manual activation and starting it later yourself from the Dashboard or with `python3 bin/fenix_cli.py activate <spec>` |
| Reject | After a second confirmation no project is created |

The "Allow framework self-improvement" switch (`self_evolution.auto_accept`) is off by default, so every suggestion needs you to click "Accept"; once on, the framework accepts suggestions automatically. Whether accepted manually or automatically, a SPEC whose name starts with `evo-` always goes through plan review, and the final push still requires you to run `/fenix-approve`.

Take the team bookmark wall: the self-review finds that the "duplicate link rule" is written in two places, the page prompt and the API validation, so changing one and missing the other is easy, and it suggests adding a uniqueness backstop to the API query and unifying the prompt. You open "View analysis conclusion" to confirm it is worth doing, click "Accept", and choose the execution timing; `spec/changes/evo-bookmark-duplicate-index/` then appears in the list, goes through review, implementation, and verification in the normal lifecycle, and finally you approve the push.

If you think the direction is right but the scope is not, say you also want to deduplicate the old bookmarks in bulk, you can reject the suggestion and write a SPEC with a clear scope yourself using `/fenix-new`.

## Expected results

- The pushed SPEC disappears from `spec/changes/` and appears under `spec/archive/2026-12-16-<name>/`, keeping files such as proposal, design, and tasks; `.fenix/STATE.archive.md` has its archived entry; the archive commit is visible in the git history; the Dashboard active list no longer shows it by default, and turning on the Archived filter brings it back.
- If archive distillation has finished, the project's "Project knowledge" tab in the Dashboard shows the updated capability pages and the distillation record; if you submitted a candidate entry, it has either been folded into a capability page and moved to `spec/knowledge/_inbox/done/`, or is still in the candidate area with the backlog count shown on the knowledge tab.
- Cross-referencing the timeline, the verification report, and the project page facets, you can read off this round's total duration and send-back rounds, token consumption, and main blocking causes, and the reusable conclusions have been written into the candidate area or the improvement suggestions.
- The `evo-*` suggestions you accepted change to "Accepted" or "Auto-accepted", and the corresponding SPECs appear in the SPEC list with `evo-` names; they advance through the full lifecycle, finally reach `pushed` after `/fenix-approve`, and are then archived and distilled in the same way.
