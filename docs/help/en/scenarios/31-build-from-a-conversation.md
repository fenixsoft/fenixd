# From conversation to requirement

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

Vague discussions in chat logs or meeting notes need to be distilled into input for `/fenix-new` first. This page gives a distilling method, lists the common questions of the clarification stage and how to answer them, and explains where the requirement files land.

## Distill the discussion

A discussion usually scatters several layers of information: who ran into what problem, what the result should look like, what is out of scope for now, and what counts as done, all mixed together in the chat log. Condensing them into four sentences makes both the agent's drafting and its verification go much more smoothly.

Take a team discussion about the team bookmark wall as an example. The raw notes read roughly as follows:

> We want to collect the links posted in the group chat onto an intranet page: whoever finds a good link posts it, recording the link, title, and tags, and you filter by tag when looking for something; do not accept duplicate links. No login or comments for now.

Condensed into four sentences, that is:

| Element | What it means | In this discussion |
|------|--------|------------------|
| Background | Who runs into what problem, in what situation | The team scatters links across the group chat and wants to manage them in one place and find them by tag |
| The wanted result | Behavior the user can see and operate | Members submit links, titles, and tags; the list filters by tag; duplicate links are rejected |
| Out of scope | What is explicitly not done this time | No login, no comments |
| Acceptance clues | How to tell it is done | Clicking a tag shows only the matching bookmarks; submitting the same link again is rejected with a message |

## Submit the requirement

The distilled description can be given to `/fenix-new` directly. Here is the team bookmark wall example:

```text
/fenix-new Build a team bookmark wall: members submit links, titles, and tags; the list can be filtered by tag; submitting a duplicate link is rejected with a message. For now only build the intranet page and the HTTP API; no login, comments, or import/export.
```

A few practical tips:

- One paragraph that explains the background and the wanted result, with the out-of-scope items and acceptance clues mentioned along the way, is enough; you do not need to think through the design details first, and the agent will ask about them in the clarification stage;
- Paste in the trade-offs already settled in the discussion, such as "no login for now", so that the agent does not grow the scope with the usual features;
- Propose one requirement at a time. The bookmark wall and "move the docs site over while you are at it" are different requirements; split them into two SPECs;
- If you have a firm implementation preference (say, the existing component library must be reused) or a mode preference, you can say `--fast-track` or `--full` directly; otherwise let the agent recommend based on complexity.

## Answering the clarification stage

The questions in the clarification stage usually revolve around "uncertainties that affect implementation or acceptance". The table below shows the common questions and ways to answer them in the team bookmark wall scenario:

| What the agent may ask | Why it asks | Example answer for the bookmark wall |
|----------------|----------|----------------|
| Where do the tags come from? Single-select or multi-select? | Decides the data source and the page interaction | Aggregated from the tags on existing bookmarks; single-select, and the filter can be cleared |
| What counts as a duplicate link? | Decides the uniqueness check and the rejection scenario | Identical after trimming leading and trailing whitespace; no case normalization |
| Should this round include login, editing, deleting, or comments? | Decides the scope and the execution mode | None of those for now; only submission, the list, and filtering by tag |
| What counts as passing verification? | Decides the verification scenarios and the acceptance criteria | Clicking a tag shows only the matching bookmarks; clearing the filter returns to all; submitting a duplicate link is rejected; the API returns correct results when filtered by tag |

Here is an abbreviated example exchange. The agent's questions and output are compressed; the wording in your session will differ.

> agent: Let me confirm a few points. (1) Are tags free-text input, or aggregated from existing bookmarks? Single-select or multi-select? (2) By what rule is a duplicate link judged? (3) Should this round include account login, editing, and deleting bookmarks?
>
> you: Tags are aggregated from existing bookmarks, single-select; a link counts as duplicate when it is identical after trimming leading and trailing whitespace; no login, editing, or deleting this time.
>
> agent: Understood. The scope is concentrated in the existing page and the corresponding query API, with no data structure changes and no more than 3 expected scenarios; I recommend fast-track.

The principle for answering is simple: **state the user behavior you actually want** and do not decide the implementation for the agent. For example, if you care about "duplicate links being rejected", you do not need to specify which field or index deduplicates; if you do have a constraint, such as "the existing API prefix must be kept", state it plainly too.

## Artifacts

Once clarification is complete, the agent writes what you confirmed into the following files.

- `spec/changes/<name>/proposal.md` records the requirement background and goals;
- `spec/changes/<name>/design.md` records the plan, the impact, and the acceptance approach;
- `spec/changes/<name>/tasks.md` records the numbered task list and the deliverables declaration;
- `.spec.yaml` records the execution mode, such as `mode: fast-track` or `mode: full`.

After the SPEC is created it enters `drafted`. It then enters `reviewing` by the plan review rules and, after the review, moves to `ready` or is frozen awaiting your ruling; it may also go straight to `ready`. If the project has `gates.promote_mode` set to `manual`, the SPEC stays in `drafted` waiting for your review, and you release it with `/fenix-ready` or "Promote to ready" in the Dashboard.

If you are not happy with the plan, just raise your change requests before the SPEC enters implementation; once you confirm it is right, it enters the scheduling pool and then completes implementation, verification, and approval as described in [Route walkthrough](34-walk-through-three-routes.md).

## Expected results

- `spec/changes/bookmark-tag-filter/` contains `proposal.md`, `design.md`, `tasks.md`, and `.spec.yaml`; the SPEC name and the wording of the documents will differ from the example, but the points distilled from the discussion and your clarification answers are all written in.
- `.spec.yaml` records the execution mode you confirmed; the acceptance points in `tasks.md` line up with the two items filter by tag and clear the filter, plus duplicate-link rejection and API filtering.
- `.fenix/STATE.md` has an entry for the SPEC with a status of `drafted`, `reviewing`, or `ready`; the Dashboard project page shows its mode marker and timeline.
- When the plan review reaches a conclusion, a review record appears on the Dashboard timeline; if it stays in `drafted`, releasing it with `/fenix-ready` should turn it into `ready`.
- If you let the loop run to the end, it eventually reaches `pushed` through `/fenix-approve`, and the verification report shows the scenarios above passing one by one.
