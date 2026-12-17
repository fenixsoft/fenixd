# From prototype to product

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

Some interface changes cannot be described clearly in words and can only be judged once you see the page; requirements like these suit a prototype first. This page explains which kinds of requirements fit a prototype, how to use the browser annotation loop, and how the approved prototype constrains the implementation.

## When a prototype fits

When the change is mostly interface and "hard to put into words but obvious when seen", producing a prototype first saves more effort than arguing in text. Common situations are:

- A new page or a large-scale redesign, where the layout, information hierarchy, and interaction paths all have several possible choices;
- Several roles see different content, for example administrators and regular members have different action buttons;
- You have a rough direction but can only judge once you see the page assembled from real components.

When `/fenix-new` decides that a requirement involves a large-scale interface change, it proposes the prototype confirmation loop first. You can also run `/fenix-prototype` on your own initiative at any time.

Situations that do not need a prototype are just as common, such as single-point small changes like adding "filter by tag" to the team bookmark wall, pure API or backend changes, and small forms whose interaction is already clear. A prototype adds one more confirmation round and has a cost of its own.

The prototype is rendered with the project's real component library as a single-file HTML page with real components and fake data. If the component library is unavailable in the current environment, it degrades to a pure HTML/CSS look-alike and a banner at the top of the page reads "Look-alike prototype · visual reference, not binding"; only prototypes built with the real component library go on to become the UI source of truth. When the agent reports the result it states which level was used, and if you see the look-alike banner, do not treat it as the interface that will ship.

## Example walkthrough

The team bookmark wall is getting a members and permissions feature: members submit bookmarks after logging in, administrators can delete any bookmark, regular members can only delete their own, and existing bookmarks need to be attributed to members. This involves a login page and a member management page, and the list page also has to show actions by role, which makes it a large-scale interface change that suits a prototype first.

```text
/fenix-prototype Create a prototype for the members and permissions rework of the team bookmark wall: the login page, the bookmark list page with delete buttons shown by role, and the member management page
```

After generating the prototype, the agent gives you a browser address with a round number, shaped like `http://home.icyfenix.cn:8787/proto/team-bookmarks/bookmark-member-permissions/?proto_round=1`. The local self-check address is `http://127.0.0.1:8787/...`; for remote access use the public address the agent gives you, plain HTTP, and do not change it to https. When a multi-page prototype switches pages, the page file name appears in the address.

## Using the annotation loop

Open the address the agent gives you; the annotation panel is in the bottom-right corner of the page.

![Hovering a block in annotation mode: orange highlight with the anchor name label in the top-left corner](../../images/16-proto-hover.png)

1. Move the mouse and click a block. In annotation mode, selectable blocks are highlighted with an orange border and their anchor name appears in the top-left corner, for example `bookmark-list-table`; after you click the target block, the panel shows the anchor name and a text snapshot of the block.
2. Write your comment in the input box and click "Submit annotation". After a successful submission the panel confirms it, and the comment is persisted in real time, so you do not need to click export. The more specific the comment, the more precisely the agent revises; for example, "Show the delete button only in the administrator view; regular members cannot see it".
3. When you need to operate the page temporarily, click "Browse mode" in the panel title bar. In annotation mode the page's own buttons cannot be clicked, which is by design; after switching to browse mode you can operate the page normally, and you switch back to annotation mode when done.
4. Tell the agent "look at the comments" or "revise per the annotations" to trigger a revision. The agent reads the annotations and revises the prototype item by item, keeps the anchor names of untouched blocks unchanged, and then gives you a new address with `?proto_round=2`; after refreshing to review it, you can add new comments or confirm.
5. State your approval explicitly, for example "the prototype is final" or "write the SPEC based on this". The agent stores the prototype together with a full-page screenshot under `specs/bookmark-member-permissions/prototype/`, and the prototype is frozen from then on.

Here is an abbreviated example exchange. The agent's questions and output are abbreviated; the wording in your session will differ.

> you: Show the delete button on the list page only to administrators; regular members cannot see it; the member management page should make it visible who is deactivated.
>
> agent: Got it. The prototype has been revised per the comments above; please see the new address with `?proto_round=2`; the `bookmark-list-table` anchor is unchanged, and the member management page has a new status column and a deactivate action.

If submission reports a failure, an HTTP 4xx usually means the page address is wrong; reopen it with the full address the agent gave you. On a timeout or when the network is unreachable, the panel automatically exports a local `feedback.json`; hand the file to the agent to put back into the prototype directory and the comments flow back. For panel details and common problems see [UI annotation](../guides/16-prototype-annotation.md).

## Constraints after approval

Once stored, the prototype is this SPEC's **UI source of truth** and has real binding force on the later implementation:

- The SPEC body declares "UI prototype (UI source of truth): `specs/bookmark-member-permissions/prototype/index.html`", and the related verification scenarios explicitly declare "the interface follows `prototype/`";
- Later implementation and review follow the prototype; when the implementation conflicts with the prototype it is escalated for you to rule on, and the implementer is not allowed to deviate on feeling;
- The page screenshots generated during verification are compared with the approved prototype, and deviations in layout, blocks, and key copy are exposed in the verification report.

If you want to change the interface after approving, that counts as a new round of prototype confirmation. Tell the agent what to change; the agent copies the prototype back to the draft directory and runs "annotate → revise → you approve → store again". Before overwriting the stored file it confirms with you first and never changes it silently.

## Expected results

- During the annotation iterations, `.fenix/prototypes/bookmark-member-permissions/feedback.json` holds the annotations you submitted, each with the anchor name, round number, and time; each round the agent gives you a new `?proto_round=N` address, and previously untouched anchor names stay unchanged.
- After approval, `specs/bookmark-member-permissions/prototype/index.html` and the full-page screenshot are in place; the SPEC documents contain the UI source of truth declaration; when you later continue with `/fenix-new` or the existing SPEC flow, both the plan and the verification scenarios reference this prototype.
- During implementation and verification, the SPEC detail timeline shows the implementation and verification records; the web scenarios in the verification report are accepted against the prototype, and the page screenshots match the approved prototype; if the implementation conflicts with the prototype, you receive a notice that needs your ruling, and the implementer's interpretation is not followed by default.
- Finally it reaches `done`, and after `/fenix-approve` the status is `pushed`; the interface on the main branch is the exact version of the prototype you approved.
