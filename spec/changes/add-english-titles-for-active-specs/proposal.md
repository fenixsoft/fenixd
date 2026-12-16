## Why

SPEC-A (`add-locale-driven-artifacts-and-titles`) introduces the `.spec.yaml` field `title_en` and makes the Dashboard pick `title_en` under the English UI locale, falling back to `title` when the English title is missing. Every SPEC that exists today only carries the Chinese `title`, so English-UI users would keep seeing Chinese subtitles until each SPEC gets an English title. SPEC-A deliberately leaves the backfill out of scope (its Non-Goals name this SPEC).

This SPEC closes that gap in one pass: every active (non-archived) change under `spec/changes/` gets a non-empty `title_en`, and a small script makes the state auditable and repeatable for any SPEC that slips through later.

## What Changes

- Add `title_en` (English display title, 5-80 characters, YAML plain-scalar safe) to the `.spec.yaml` of every active change under `spec/changes/`, authored from each change's `proposal.md` (and `design.md` when the proposal is ambiguous). Both this SPEC and SPEC-A are in scope and already carry their English titles; the backfill covers every other active change.
- New script `scripts/backfill_spec_title_en.py` with three subcommands: `list` (active changes missing `title_en`), `set <name> <title>` (line-level insertion that preserves the rest of the file byte-for-byte), `verify` (exit 0 only when every active change has both `title` and `title_en`). The `set` path never rewrites or reorders other lines, so `mode`, `title`, and comments are untouched.
- Unit tests for the script against temporary fixture trees (insertion after `title:`, insertion at end of file when no `title` line exists, idempotent re-run, refusal of YAML-unsafe titles).
- One provenance line in the knowledge page `spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md` recording that the active set was backfilled.

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `spec-chinese-title`: the existing "存量回填" (stock backfill) requirement is extended from the Chinese `title` to both languages: every active change carries `title` and `title_en`, and `verify` is the auditable check.

## Impact

- Data only: `spec/changes/*/.spec.yaml` (one added line per file). No `core/`, frontend, prompt, or state-machine change.
- New script `scripts/backfill_spec_title_en.py` and its tests.
- Depends on SPEC-A for the `title_en` field semantics, the Dashboard fallback, and the promotion-lint warning; this SPEC is registered with `depends_on: add-locale-driven-artifacts-and-titles` and must not start before SPEC-A is merged.
- Archived SPECs under `spec/archive/` are out of scope (they are never edited after archiving; the Dashboard already falls back to `title` for them).

## Docs Impact

```yaml
impacted_docs: []
knowledge_pages:
  - spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md
no_impact: null
```
