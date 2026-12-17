# Route walkthrough

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

Using the team bookmark wall as the example, this page walks each of the three routes once, the fast-track small change, the full standard loop, and the first SPEC on an existing project, comparing when each fits, its execution mode, and how long it takes.

The whole page uses the fictional example application **team bookmark wall**. It is an intranet page where members submit links, titles, and tags; the list filters by tag; duplicate links are rejected; and it has both a page and an HTTP API. The durations below are experienced ranges for ordinary-sized projects; they vary with the model and the repository size and are also affected by the number of clarification rounds and verification send-backs, so take the Dashboard timeline you actually see as authoritative.

## The three routes at a glance

| Route | What it does | Mode | Approximate duration |
|------|--------|------|----------|
| Route 1: small change | Add a filter by tag to the team bookmark wall | fast-track | About 15–40 minutes |
| Route 2: standard loop | Add member login and permission management to the team bookmark wall | full | About 1–3 hours |
| Route 3: first SPEC on an existing project | After onboarding the existing team bookmark wall repository, add filter by tag first | fast-track (first) | About 1–2 hours (including preparation) |

## Route 1: fast-track small change

The team bookmark wall already has a list page and a query API, and now needs "filter by tag". It only changes the existing list page and the corresponding query API, changes no data structures, and needs no more than 3 verification scenarios, which fits fast-track.

1. Propose the requirement with the following command:

   ```text
   /fenix-new --fast-track Add a "filter by tag" feature to the team bookmark wall: add a tag filter at the top of the bookmark list page, clicking a tag shows only bookmarks with that tag, and clearing the filter returns to all bookmarks; the backend provides a query API that filters by tag
   ```

2. Answer the agent's clarifying questions, which cover where the tags come from, single- or multi-select, and whether to paginate. After you confirm, the agent generates the proposal, design, and tasks documents under `spec/changes/bookmark-tag-filter/` plus `.spec.yaml` (`mode: fast-track`).
3. Once the SPEC enters `ready`, the daemon dispatches a fast-track agent that implements the code, designs the verification scenarios, and runs them in the same worktree; the status passes through `implementing` → `implemented` → `testing` → `verified` → `done`.
4. Run `/fenix-approve` to review the diff and confirm the push; the status enters `pushed`.

A typical rhythm is a few minutes of clarification, ten-odd to twenty-odd minutes of automatic runs, and a few minutes of approval, about 15–40 minutes in total.

### Expected results

- `spec/changes/bookmark-tag-filter/` contains the complete set of three documents and `.spec.yaml`, with `mode` set to `fast-track` in `.spec.yaml`.
- On the Dashboard project page the SPEC carries the fast-track mode marker and has a complete timeline; its status in `.fenix/STATE.md` is `pushed`, and `/fenix-status` shows it as pushed.
- `.fenix/verify-progress/bookmark-tag-filter/` holds the verification report and evidence; the web scenario verifies filtering by tag and clearing the filter, the api scenario verifies filtering by tag, and both pass.
- The bookmark list page on the main branch has the tag filter; clicking a tag shows only the matching bookmarks, clicking clear returns to all, and the HTTP API returns results filtered by tag.
- Next you can do the archiving and knowledge backfill in [After push](35-after-push.md); if the requirement grows, see Route 2.

## Route 2: full standard loop

This time the requirement changes: the team bookmark wall is getting member login and permissions. Members submit bookmarks after logging in, administrators can delete any bookmark, regular members can only delete their own; existing bookmarks have to be attributed to members, and an initial administrator needs to be kept on first onboarding. It spans pages, the API, and a data migration, and it also has to distinguish the buttons different roles see, with more than 3 verification scenarios expected, which fits the full standard loop.

1. Propose the requirement with the following command:

   ```text
   /fenix-new Add member login and permission management to the team bookmark wall: members submit bookmarks after logging in; administrators can delete any bookmark, regular members can only delete their own; existing bookmarks are attributed to members, and one initial administrator is kept
   ```

2. The agent first asks about the login method and the role division, as well as the attribution rule for existing bookmarks and the delete confirmation interaction, and then generates the complete SPEC (`mode: full`). Under the default settings the plan goes through an independent review first and enters `ready` after the review passes or is repaired in place; if the review rejects it, the SPEC stops at `blocked` waiting for your ruling, and you can unfreeze it for re-review in the Dashboard or revise the plan, releasing it once the plan is confirmed workable.
3. The daemon first dispatches the implementer to implement in an isolated worktree and merge back to the main tree; the verifier then runs the scenarios one by one against the fresh instance from this build, and planner-judge makes the gate verdict. When verification finds a defect the SPEC enters `bug-found`, is fixed, and is verified again, entering `verified` → `done` only once it passes.
4. Once the SPEC reaches `done`, run `/fenix-approve` to review the changes and push; the status reaches `pushed`.

The expected verification surface is much larger than in Route 1, covering the web and api scenarios below.

| Scenario | What is verified |
|------|----------|
| web | Unauthenticated users are redirected to the login page; regular members cannot see the button for deleting other people's bookmarks; administrators can see it and delete any bookmark |
| api | Unauthenticated access is refused; a regular member deleting someone else's bookmark is refused; an administrator deletes successfully; existing bookmarks are attributed correctly |

The typical duration is about 1–3 hours. If the repair loop runs an extra round, or the plan review needs your ruling, the time extends accordingly.

### Expected results

- `spec/changes/bookmark-member-permissions/` has the complete set of artifacts, with `mode` set to `full` in `.spec.yaml`.
- The Dashboard timeline shows the plan review record and the implementer, verifier, and planner-judge records; if a send-back happened, you can also see `bug-found` and the re-verification rounds.
- In the report under `.fenix/verify-progress/bookmark-member-permissions/`, the web and api scenarios list their results and evidence one by one, including page screenshots and API responses; there are no failures that mistook an environment fault for a product defect.
- On the main branch login works, role-based button visibility and permission checks work too; existing bookmarks are all attributed to members, the initial administrator can log in normally, and the data migration result follows the rules confirmed during clarification.
- The status reaches `pushed`; for the subsequent archiving and knowledge backfill see [After push](35-after-push.md).

## Route 3: first SPEC on an existing project

This time treat the team bookmark wall as an existing repository with code and commit history that is onboarding Fenix for the first time. This route adds onboarding preparation, but the first SPEC is still a small requirement: verify the whole chain at minimum cost, from build and start through the readiness probe and the verification scenarios, so that it all works on the old repository.

1. Prepare as described in [Onboarding an existing codebase](33-onboard-an-existing-codebase.md): write `CLAUDE.md` (adding an `AGENTS.md` pointing to it when the dsh channel is used), write `.fenix/verify.yaml` from scratch, and confirm the knowledge index entry point. Then run `/fenix-setup`, and use `/fenix-status` to confirm the daemon is running and the Dashboard project card shows "Running".
2. The first SPEC is still "filter by tag", which can use fast-track, with the following command:

   ```text
   /fenix-new --fast-track Add a "filter by tag" feature to the team bookmark wall: add a tag filter at the top of the bookmark list page, clicking a tag shows only bookmarks with that tag, and clearing the filter returns to all bookmarks; the backend provides a query API that filters by tag
   ```

3. The first verification round actually goes through the `prepare` build, the `serve` instance start, and the `ready` readiness probe of `verify.yaml`, followed by the web and api scenarios. If the build command is wrong, or the instance does not start, or the readiness probe has no discriminating power, the SPEC stops on the verification environment problem and gives you a hint; fix `.fenix/verify.yaml` as prompted and let it verify again, and do not force a status change to skip.
4. Once verification passes and the SPEC reaches `done`, run `/fenix-approve` to push, then archive and backfill knowledge.

Preparation usually takes 15–30 minutes, including writing the conventions and `verify.yaml` and running setup; the first SPEC takes about 20–60 minutes, about 1–2 hours in total.

### Expected results

- The repository root has `CLAUDE.md` (and `AGENTS.md` as needed), `.fenix/verify.yaml` is committed and is not an all-commented template, and the rest of the `.fenix/` runtime files are not tracked by git.
- `/fenix-status` works, and the Dashboard project card shows "Running"; the project description has been generated.
- The timeline and verification report of the first SPEC `bookmark-tag-filter` show that the instance was started by this round's `prepare` + `serve`, and both the web and api scenarios pass; there were no contract template state or build environment blocks.
- The status reaches `pushed`; the bookmark list page on the main branch can filter by tag, and the API returns results by tag.
- Once the first SPEC is stable, you can hand the larger member permissions requirement to the full standard loop as in Route 2; for archiving and knowledge distillation see [After push](35-after-push.md).
