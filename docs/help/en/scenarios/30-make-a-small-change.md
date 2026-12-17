# Small change scenario

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page explains which changes do not need a SPEC, which ones fit fast-track, and walks the small-change flow end to end with the "filter by tag" requirement for the team bookmark wall.

## Changes that do not need a SPEC

Not every change deserves a SPEC. Changes like the following can be made and committed directly:

- Fixing typos and comments, formatting, or sample text without touching any product behavior;
- Local experiments or throwaway scripts, and ideas you only want to try in your own workspace;
- Changes so small that you could not say "how to verify it works" either; you are just tidying up.

The cost of editing directly is bypassing Fenix's isolation and evidence chain: no isolated worktree, no automatic verification or verification report, no independent review as a backstop; when something goes wrong, all you have is your own checking and the git history.

Whenever you touch product behavior or a configuration contract the team shares, including API responses and page interactions, going through a SPEC is recommended even for a few lines, so that a verifiable record is left behind. When in doubt, one fast-track run does not cost much.

## When fast-track fits

After clarification, `/fenix-new` evaluates the requirement's complexity and gives an explicit fast-track or full recommendation, which is written to the SPEC's `mode` field once you confirm it. The evaluation refers to the dimensions below; for details see [Core concepts · full mode vs fast-track mode](../getting-started/02-concepts.md#execution-modes-compared):

| Dimension | What fits fast-track |
|------|------------------------|
| Impact | A single-point small change that does not touch core flows |
| Number of modules | The change stays within a single module |
| Data structures | No database schema or configuration schema migration |
| Verification size | No more than 3 verification scenarios expected |

You can also pass `--fast-track` to request fast-track explicitly, or `--full` to demand the full loop explicitly. fast-track merges implementation and verification into one agent call, which is faster and cheaper in tokens; when it fails, recovery still goes through the fast-track wrap-up path and does not switch to the full loop automatically. So when you are not sure whether a requirement is "small enough", full is the safer choice.

Take the team bookmark wall: adding "filter by tag" to the bookmark list only changes the existing list page and the corresponding query API, involves no data structure migration, and needs no more than 3 verification scenarios, which makes it a good fit for fast-track.

## Example walkthrough

The team bookmark wall is a web application on the intranet. Members submit links, titles, and tags; the list filters by tag; duplicate links are rejected; it has both a page and an HTTP API.

### 1. Propose the requirement

```text
/fenix-new --fast-track Add a "filter by tag" feature to the team bookmark wall: add a tag filter at the top of the bookmark list page, clicking a tag shows only bookmarks with that tag, and clearing the filter returns to all bookmarks; the backend provides a query API that filters by tag
```

### 2. Answer the clarifying questions

Before drafting, the agent confirms a few points that affect acceptance. Here is an abbreviated exchange:

> agent: I will handle this change as fast-track. To confirm: is the filter single-select or multi-select? Where do the tags come from? Does a changed filter result need pagination?
>
> you: Single-select; the tags are aggregated from the tags on existing bookmarks; no pagination, show everything at once.

The agent's questions and output are abbreviated; the wording in your session will differ.

If you notice that your answer changed the scope (say, you now want multi-select filtering or pagination), just add a clarification; the agent adjusts the plan accordingly and, when necessary, re-evaluates whether fast-track still fits.

### 3. Confirm the plan and artifacts

Once clarification ends, the agent generates `proposal.md`, `design.md`, and `tasks.md` under `spec/changes/bookmark-tag-filter/` and writes `mode: fast-track` into `.spec.yaml`. The SPEC status starts from `drafted` and, by the plan review rules, enters `reviewing` or goes straight to `ready`. You can see it in the Dashboard or with `/fenix-status`.

### 4. Hand it to the daemon

Once the SPEC enters `ready`, the daemon dispatches a fast-track agent that completes the implementation in the same context and the same worktree, designs and runs the verification scenarios, and reports the result; the status passes through `implementing` → `implemented` → `testing` → `verified` → `done`. The expected verification surface is small; typical scenarios are:

- Clicking a tag on the page shows only bookmarks with that tag;
- Clearing the filter brings all bookmarks back;
- The HTTP query API returns filtered results by the tag parameter.

You can track the task checkboxes and the verification report with `/fenix-process bookmark-tag-filter`, or watch the timeline and scenario results on the SPEC detail page in the Dashboard.

### 5. Approve and push

Once the SPEC reaches `done`, run `/fenix-approve` to review the diff; after you confirm, it is pushed and the status enters the terminal state `pushed`.

## Expected results

- `spec/changes/bookmark-tag-filter/` contains `proposal.md`, `design.md`, and `tasks.md` (all tasks checked) plus `.spec.yaml` (with `mode: fast-track`).
- The SPEC's status in `.fenix/STATE.md` is `pushed`; the Dashboard project page shows the fast-track mode marker and the complete timeline (`implementing` → `implemented` → `testing` → `verified` → `done` → `pushed`).
- `.fenix/verify-progress/bookmark-tag-filter/` holds the verification report and evidence, with both the web and api scenarios passing; no failure screenshots are left behind.
- `/fenix-status` shows the SPEC as pushed; the bookmark list page on the main branch has the tag filter, clicking a tag shows only the matching bookmarks, the HTTP API returns correct results by tag, and clearing the filter returns to all bookmarks.
- Next you can continue with archiving and knowledge backfill in [After push](35-after-push.md), or look at the full-loop routes in [Route walkthrough](34-walk-through-three-routes.md).
