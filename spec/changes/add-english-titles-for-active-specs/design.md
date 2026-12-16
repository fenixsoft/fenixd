## Context

- `.spec.yaml` per change: `schema`, `created`, optional `mode`, `title` (Chinese), and from SPEC-A onward optional `title_en`. Read side and lint read it with `yaml.safe_load`; SPEC-A's lint keeps `title` mandatory and only warns on a missing `title_en`.
- Active set at drafting time: 54 directories with a `.spec.yaml` under `spec/changes/` (52 pre-existing, plus SPEC-A and this SPEC), out of 55 directories total — `redesign-command-center-ledger/` holds only a `prototype/` tree and a `request.md`, has no `.spec.yaml`, and is not part of the active set (active change = directory under `spec/changes/` containing a `.spec.yaml`; `list`/`verify` enumerate via the `.spec.yaml` files). All 52 pre-existing files carry `title`; none carry `title_en`. SPEC-A and this SPEC already carry both.
- `title` was originally backfilled by a one-off script for the Chinese title (archived SPEC `add-spec-chinese-title`, task "存量回填"); that script is not in the tree any more, which is why this SPEC ships a reusable script instead of a throw-away.
- Titles are display names only: ids, paths, state machine, signals all use the kebab-case `name`. A wrong or missing `title_en` can never break scheduling; it only affects the subtitle shown under the English UI locale.
- The knowledge page `spec-chinese-title.md` is modified by SPEC-A first (depends_on guarantees ordering); this SPEC only appends a provenance line and one sentence to the backfill rule.

## Goals / Non-Goals

**Goals**

- G1: every active change has a non-empty, YAML-safe `title_en` that faithfully paraphrases its Chinese `title` / proposal (not a word-by-word transliteration of the kebab-case name).
- G2: the backfill is auditable (`verify`), repeatable (`list` shows stragglers), and does not touch any other line of `.spec.yaml`.
- G3: the script is safe to re-run at any time (idempotent) so future SPECs created without `title_en` (e.g. by the code-fix lane, which generates no titles) can be topped up with one command.

**Non-Goals**

- No translation of proposal/design/tasks content.
- No archived SPEC edits.
- No lint hardening (SPEC-A owns the warning-level lint; making `title_en` mandatory is a separate decision).
- No Dashboard or API changes.

## Decisions

- **D1 Line-level insertion, never yaml dump.** `set` finds the `title:` line and inserts `title_en: <value>` right after it; if there is no `title:` line it appends at the end of the file. The rest of the file is written back byte-for-byte (same approach as `scripts/add_project_description_en.py` for `description_en`). Re-dumping through `yaml.safe_dump` would reorder keys, drop comments, and change quoting, which the promotion lint and diff reviewers do not expect.
- **D2 Title quality is authored, not generated from the name.** The implementing agent reads each `proposal.md` and writes an English title that says *what the change does*, mirroring the discipline the Chinese title follows ("描述「做什么」，不逐词直译英文名"). Length 5-80 characters, plain scalar (no leading quote/`[`/`{`/`&`/`*`/`%`/`@`/`!`, no `: ` sequence, no trailing backslash). The script rejects a value that `yaml.safe_load` would not read back as the same string.
- **D3 `verify` is the acceptance check, not a pytest over the live tree.** A unit test asserting "all active SPECs have `title_en`" would start failing the moment a new SPEC is drafted without one, which is a workflow signal, not a regression. The pytest suite covers the script's behaviour on fixtures; `verify` (exit code) is run as the closing check of this SPEC's own implementation and can be wired into any future CI gate separately.
- **D4 Scope computed at run time, not hardcoded.** The agent runs `list` first and iterates over its output; the Deliverables section enumerates the files known at drafting time, and any change created between drafting and implementation is still covered because `list` is the source of truth. `verify` must pass before the result file is written.
- **D5 Knowledge page: one sentence plus one provenance line.** The page's "存量回填" rule gains "English titles for the active set were backfilled by this SPEC; `scripts/backfill_spec_title_en.py verify` is the audit"; the provenance section gets a line referencing this SPEC. No `rev` bump beyond SPEC-A's (SPEC-A bumps it; this SPEC appends).

## Risks / Trade-offs

- **Awkward or unfaithful English titles.** Mitigation: author from `proposal.md`, keep the 5-80 character discipline, and keep the Chinese `title` as the primary display for the zh locale; `title_en` is a subtitle.
- **Concurrent edits to the same `.spec.yaml` files by other lanes.** The active set includes SPECs that are being implemented right now; their `.spec.yaml` is rarely touched after creation (only `--modify` or `title` updates). `set` is line-level and idempotent, so a conflicting edit would surface as a merge-back conflict, not silent loss; the agent re-runs `list`/`verify` after any conflict resolution.
- **Merge-back with SPEC-A's own `.spec.yaml`.** SPEC-A's file already has `title_en`; `list` will skip it, so this SPEC never rewrites SPEC-A's file.
- **Empty `impacted_docs`.** Declared explicitly; the user-facing documentation of bilingual titles belongs to SPEC-A.
