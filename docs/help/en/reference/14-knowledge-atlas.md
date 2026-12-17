# Knowledge source of truth

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This chapter explains what the knowledge source of truth is, how the directory and capability pages are organized, how the distillation, backfill, audit, and candidate-area folding lanes work, and how to use index-first navigation when looking up rules day to day. The knowledge source of truth is Fenix's long-term memory layer: it distills the rules, decisions, and constraints from archived SPECs that are still in force into a set of human-readable, verifiable, traceable Markdown pages under `spec/knowledge/`, committed with the repository.

One sentence on how it relates to the archive: `spec/archive/` answers "what happened in the past" and `spec/knowledge/` answers "what rules the system follows now"; the former is history, the latter is the law in force. The two point at each other through the links in the Provenance section (`## 溯源`) of each capability page: the source of truth does not rewrite history, and the archive does not pass itself off as the present.

## Directory organization

The source of truth is fixed at `spec/knowledge/` under the repository root:

```text
spec/knowledge/
├── index.md                    # Source of truth navigation home (catalog of capability domains)
├── domains/
│   ├── <domain>/
│   │   ├── _domain.md          # Domain description (the domain's boundaries, ownership criteria, and list of capability pages)
│   │   └── <capability>.md     # Capability page: the single source of facts for the rules currently in force
│   └── ...
├── _inbox/                     # Candidate area: manually delivered troubleshooting/project conclusions (moved into done/ after a successful fold, kept for provenance)
├── adr/
│   ├── index.md                # ADR index (number, title, status)
│   └── ADR-NNN-*.md            # Architecture decision records (accepted / superseded / retired)
└── log.md                      # Chronicle: the daemon code side appends flow lines when a distillation/fold/backfill/audit round wraps up
```

The three navigation layers each have their own job: `index.md` is the master catalog, listing each domain's introduction, capability count, and update time grouped by capability domain; the `_domain.md` in each domain directory explains what the domain covers and which capability pages make it up; the capability pages are where the rules actually land. Capability domains are produced by automatic clustering in the distillation run, with no hand-made list preset, so do not create domains by hand or force-rename them; otherwise the next distillation round will put the navigation layer back according to its own clustering.

The hierarchy of `index.md` is "group → domain → capability": the capability domain table is aggregated by group (Projects and specs, Execution lanes, Runtime and daemon, Models and cost, Frontend interaction, Operations and self-healing, Engineering and quality, Documentation and knowledge), with one row per domain and the numbering in its own column. Grouping and numbering are only navigation-layer display; domain slugs, directory names, and machine interfaces are unaffected. Each domain introduction is required to be 2-3 sentences covering the domain's main capability areas, so that you can tell "which domain my task belongs to" from the index alone without opening any `_domain.md` first.

## Capability page schema

The capability page is the smallest unit of the source of truth: one page per capability. Its structure is fixed as follows (the section headings are literal and machine-checked, so they stay in Chinese on real pages):

```markdown
<!-- knowledge: capability=超时治理 rev=3 sources=arc-a1,arc-b2 -->
# 超时治理

<一句话角色说明>

## 规则

- 全局请求超时：300 秒。

## 代码锚点

- 主实现：core/xxx.py
- 单源符号：core/xxx.py:DeadlinePolicy
- 消费方：core/pm_engine/engine.py
- 守卫测试：tests/test_timeout.py

## 溯源

- spec/archive/arc-a1
```

The HTML comment marker right after the H1 at the top of the page is the machine interface, recording the capability name, revision number, and source list; scripts use it to resolve capability ownership and the provenance chain. Each entry in `sources` must be a real archive directory (pages reconstructed from prehistory may use `git:<range>` anchors); dangling sources are caught by the audit lane.

The `## 规则` (rules) section holds only the business rules currently in force, and they must be current facts rewritten by the distillation run in a consistent style: mechanically copying the change text is forbidden, and so is historical narration such as "this SPEC added / fixed / it used to be / it was changed to". When several SPECs have modified the same capability one after another, the rules section keeps only the final state; superseded old rules simply disappear instead of sitting next to the new ones. To find out where a rule came from, read the Provenance section, not the rules section.

The `## 代码锚点` (code anchors) section is an optional implementation locator, organized under four fixed labels: 主实现 (main implementation), 单源符号 (single-source symbols), 消费方 (consumers), and 守卫测试 (guard tests). The granularity discipline is file-level path plus symbol name, and line numbers are forbidden (line numbers always rot); paths in the section must point to real files in the repository on disk. When a pure contract/process capability has no implementation carrier, the section may be omitted or contain a single line saying "no independent implementation carrier". Dangling anchors are reported by the audit into the "pending human" tier and are never deleted mechanically, because fixing them needs semantic judgment.

A single page has a hard cap of 150 lines. When the cap is exceeded, distillation must deal with it rather than let it through: prefer splitting into primary and secondary shards (the marker gains `part=<n>`, and secondary pages are titled "<capability name> (continued N)"); if it cannot be split, tighten the wording. Merge semantics aggregate by capability name and rewrite all shards of that capability as a whole.

## What goes in and what does not

The source of truth only holds resident knowledge about "what is the case now"; the criterion matters more than length:

| Item | Description |
|---|---|
| Goes in | Business rules that hold stably across SPECs, protocol constraints, threshold definitions, implementation locations, and guard locations |
| Does not go in | One-off troubleshooting processes, the error codes and raw logs of the moment, retired designs, change narratives. These belong in archived SPECs, git history, or the `_inbox` candidate originals |
| Retire the capability, delete the page | When the capability itself is removed from the product, its capability page is deleted outright, with no "retired" tombstone page left behind: a tombstone pays a reading cost in every session. The same batch of actions removes the row from the domain table and appends a retirement note at the end of the table, flips the related ADR status to retired, updates the capability count in `index.md`, and records it in `log.md`. For the full sequence see the `knowledge-retirement-runbook` capability page in the knowledge source of truth domain |
| No generation prefixes in names | Capability pages use functional names; `v2-` / `v3-` style names are not allowed |
| Navigation layer timestamp | The second line of `index.md` and of each `_domain.md` is a last-updated stamp refreshed by distillation; the update time of capability pages and of the _domain table is refreshed only when this round actually rewrites them, and untouched pages keep their previous value |

## Archive distillation chain

Archiving is distilling: when a SPEC is approved through `/fenix-approve`, pushed, and archived, the framework registers it in the distillation ledger and dispatches a distillation run automatically (the archive action in the Dashboard goes through the same path; after a daemon restart, re-dispatch resumes from the pending ledger). The distillation run reads the proposal / design / tasks archived in this round plus the existing capability pages, rewrites the rules still in force into the matching capability pages or creates new ones, runs the full `validate_knowledge` check, and commits automatically.

Distillation batches have failure retry and escalation: failed items stay in the pending ledger and retry with backoff, and once an item is over 72 hours old it escalates to a major alert that bypasses throttling; a single failed batch does not block later batches. Progress and terminal states can be viewed in the Dashboard project knowledge tab and on the run timeline. Wrapping up a batch writes a `log.md` chronicle line and records the agent's own summary in the run artifacts (the terminal result line).

## `_inbox` candidate area backfill pipeline

`_inbox/` is the entry point through which interactive sessions (Claude Code / dsh / daemon lanes) flow back into the source of truth. Any troubleshooting conclusion, project decision, or environment fact worth keeping can be written as free-format Markdown and dropped into `spec/knowledge/_inbox/`. Candidate entries are not bound by the capability page contract (no marker, 150-line cap, or provenance section required); they only need to explain the background, conclusion, and evidence clearly, with the conclusion stating the current fact rather than a change narrative.

The candidate area takes no part in regular validation: both `validate_knowledge` and the audit lane explicitly exclude `_inbox/**` from their scan scope, so candidate entries are never judged violations over formatting. A non-empty candidate area is not a dispatch condition on its own either; no run is started just for folding.

Folding happens inside the distillation batch (piggybacked): before distilling the round's SPECs, each distillation round first digests the `_inbox/` backlog in entry order, folding each entry into the related capability page or creating a new one. Each entry is committed independently and the process is interruptible; a real-time validation runs before the fold is persisted, and if it fails the entry is not persisted, stays where it is for the next round to retry, and a failure line is written to `log.md`. After a successful fold the entry is moved into `_inbox/done/` and kept permanently, and the `sources` of the capability page marker appends that entry's `done/` path (the candidate original stays permanently on record; never delete or alter it).

Folding carries a definite time tax: each backlogged entry is a complete sub-run (spawn, read archives, edit pages, validate, commit), typically 2-8 minutes, and it runs serially with the round's distillation; the larger the backlog, the more the batch's total time inflates linearly. Heavy submissions therefore lengthen the next distillation round; this is not a fault.

Backlog visibility is covered by the audit as a fallback: the audit checks the `_inbox/` backlog, with thresholds of 10 backlogged entries or the oldest entry having waited 7 days; when triggered it writes a `log.md` lint reminder line and updates the backlog count on the Dashboard knowledge tab (including how many days the oldest entry has waited), without going through human alerts.

## audit

The daemon main loop wakes every 300 seconds and runs an audit when a new calendar day has arrived and `knowledge.audit_enabled` is on (at most once per lane per day; an exception leaves the day stamp unwritten and it retries next cycle). The audit covers six kinds of defects:

1. Rule contradictions within a page or across pages (the same fact stated inconsistently in two places);
2. Dangling provenance links (pointing to archive directories that do not exist);
3. Rules duplicated across pages (the same rule stated in several capability pages);
4. A single page exceeding the 150-line cap;
5. ADR defects (a broken supersede chain, the body of an accepted ADR modified, the index status disagreeing with the entry header);
6. Dangling code anchors or line-number shape violations.

Handling has two levels. **Mechanical items are fixed and committed directly**: dangling provenance lines, format violations such as trailing whitespace, and ADR index status disagreeing with the entry header are fixed, pass `validate_knowledge`, and are committed as `[fenix] knowledge: audit fix <summary>`. **Semantic items are rewritten**: for contradictions and near-duplicates across capability pages the script only does a first screening (erring on the loose side) and dispatches a targeted distillation run for each item to rewrite the affected pages; if the run judges "no contradiction" it ends with zero changes (counted as a false positive), and if validation still fails two rounds after the rewrite, the half-finished work is rolled back and `.fenix/todo.md` gets an entry for a human.

The audit report lands in `.fenix/knowledge_audit_report.md`: counts and details for four categories (pass / fixed / rewritten / pending human), plus a size trend: when the total line count of the source of truth has grown by more than +10% since last time, the whole report is marked "needs trimming" with a list of candidate pages. Dangling anchors and line-cap overruns, the two kinds of pending-human findings, are logged one line per page into the project `todo.md`, and the whole line is removed once handled so no stale debt lingers.

Suspicions raised by the audit lane have cross-day memory: when the same suspicion goes through several consecutive review rounds without a definitive verdict it is escalated for human handling, and the knowledge page involved gets an overdue disputed annotation. The machine-validation side of the audit is deliberately separated from the folding hard gate: `validate_knowledge` is a hard gate for the whole tree, and one stale anchor should not block content folding for the entire tree.

## Existing archive backfill

Backfill is not attached to a daemon cycle and is activated manually as needed (suitable when adopting the source of truth for the first time or when existing archives have piled up):

```bash
python3 -m core.knowledge_backfill --project-root .
```

The flow is: when the catalog is missing, a clustering bootstrap run is dispatched first to produce the domain skeleton and navigation pages → batch distillation runs are dispatched per domain (≤20 archives per batch) → each batch is committed by pathspec after full validation (`[fenix] knowledge: backfill batch N/total`) → a summary is printed once it converges. The progress ledger is `.fenix/knowledge_backfill.jsonl` (pending / distilled / failed); rerunning after an interruption only processes pending/failed entries; a single failed batch does not block later batches, and failed items are registered in `todo.md`.

During backfill the whole tree has a single writer: while the backfill lane is running you should not edit capability pages by hand, or the edits and the bulk rewrite will overwrite each other. Once backfill completes, day-to-day increments are carried on by the two automatic chains, "archive is distill" and `_inbox` folding.

## Dashboard tab and configuration

The "Source of truth" card on the Dashboard Settings page (Configuration → Archive tab) provides two switches:

| Switch | Configuration key | Default | When off |
|---|---|---|---|
| Knowledge source of truth (master switch) | `knowledge.enabled` | On | Archiving still completes, but no distillation run is dispatched |
| Periodic audit | `knowledge.audit_enabled` | On | The daemon no longer runs the daily audit |

The switches are saved together with the Settings page and written to the `knowledge:` section of `.fenix/config.yaml`; after saving they take effect through configuration hot reload (about 30 seconds), with no restart needed. Besides these two switches, the `knowledge` section also has keys such as the suspicion review round count, the overdue days, and the distillation model, all YAML-only; for full definitions see [Configuration reference · knowledge](09-config.md#knowledge-project-knowledge-source-of-truth).

The project knowledge tab provides read-only browsing: it loads the index and ADR views on demand and writes nothing to disk; the `_inbox` backlog count is displayed here too.

## index-first consumption discipline

The source of truth is written for humans to read, not for self-consumption. Six daemon prompt lanes (planner-plan, implementer, code-fix, administrator, self-review, arbiter) share one index-first discipline with interactive sessions:

- **Trigger**: when taking on a troubleshooting, project-proposal, or implementation task, read `spec/knowledge/index.md` first to identify the relevant capability domains; this is a hard discipline. If a relevant domain is hit, you must drill into that domain's `_domain.md` and the related capability pages before acting; if nothing is hit, you may skip it. Reading everything just to follow the process is forbidden; the discipline's anti-goal is formalistically inflating token cost.
- **Existence condition**: when the project does not yet have a `spec/knowledge/` directory, skip silently, with no error and no new configuration gate.
- **Per-lane emphasis**: the implementer checks the capability pages of the domain the module belongs to before changing it, and guessing at existing behavior from memory is forbidden; the planner checks for duplicates before proposing a project, to prevent duplicate projects; code-fix aligns with existing rules and past fix conventions before fixing; the administrator checks the domains related to the signal first when troubleshooting a predicament, and searching the code base from scratch to redo archaeology is forbidden; self-review reconciles against existing capabilities, and already-distilled rules do not count as new findings; the arbiter calibrates the disposition surface by the distilled rules.
- **Flow-back of conclusions**: troubleshooting / project conclusions worth keeping are delivered to `spec/knowledge/_inbox/`; when the directory does not exist yet, hold off and do not create it yourself. The interactive session's `CLAUDE.md` and the in-repo `fenix-new` and `fenix-process` skills each carry the same pointer.

## Relationship with the help documentation set

The help documentation (`docs/help/`) and the knowledge source of truth (`spec/knowledge/`) describe the same capability list in two forms, addressed to two kinds of readers and carrying two kinds of responsibility:

| Dimension | Help documentation set | Knowledge source of truth |
|------|------------|------------|
| Readers | People who use and operate Fenix | Agents and people who keep developing and maintaining Fenix |
| Tone | Teaching and operating guidance (how to use) | Rule statements (what is the case now) |
| Unit | Long chapters grouped by reader task | One page of current rules per capability |
| Evolution | Revised along with the product and user tasks | Distilled from archived SPECs, keeping only the final state |
| History | Carries no change history | Carries no change history; provenance points to the archive |

The two should therefore not copy each other's body text: the help documentation needs to explain "why, how to operate, what to do when something goes wrong", while a knowledge page only states "what the current rule is" and gives implementation anchors. The same capability appearing on both sides is normal: they are two sides of the same coin, not duplicate maintenance. When you find the help documentation disagreeing with actual behavior, calibrate the documentation against the code and the knowledge page first; when you find a knowledge page disagreeing with actual behavior, it means distillation missed something or the code has changed, so go through audit rewriting or submit to `_inbox`.

## Related documents

- [Configuration reference · knowledge](09-config.md#knowledge-project-knowledge-source-of-truth) — Source of truth switches and distillation lane configuration keys
- [Files and data map](10-artifacts.md) — Where `spec/knowledge/` sits in the project file map
- [Archive distillation and the knowledge tab](../guides/08-dashboard.md) — Browsing and operation entry points on the Dashboard side
- [Best practices · knowledge backfill discipline](../guides/20-best-practices.md#knowledge-backfill-discipline) — A practical summary of backfill and consumption discipline
