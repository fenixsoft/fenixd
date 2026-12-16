# spec-chinese-title Spec (delta)

## MODIFIED Requirements

### Requirement: 存量回填

The stock backfill SHALL cover both display titles: every active change carries a non-empty `title` (Chinese) and a non-empty `title_en` (English, 5-80 characters, YAML plain-scalar safe). An *active change* is a directory under `spec/changes/` that contains a `.spec.yaml`; directories without one (prototype-only strays, e.g. `redesign-command-center-ledger/`) are not part of the active set, and `list` and `verify` enumerate active changes via their `.spec.yaml` files. `scripts/backfill_spec_title_en.py` SHALL provide `list` (active changes missing `title_en`), `set <name> <title>` (line-level insertion that leaves every other byte of the file untouched; an unknown `<name>` is refused with a non-zero exit and no file created or touched) and `verify` (exit 0 only when the active set is complete). Archived SPECs are not edited.

#### Scenario: Backfill completeness
- **WHEN** `python3 scripts/backfill_spec_title_en.py verify` runs after the backfill
- **THEN** it exits 0 and prints the count of active changes, all of which carry both `title` and `title_en`

#### Scenario: Straggler detection
- **WHEN** a new active change is created without `title_en` and `list` runs
- **THEN** the change name is printed and `verify` exits non-zero

#### Scenario: Byte-preserving insertion
- **WHEN** `set <name> <title>` runs on a `.spec.yaml` that has a `title:` line
- **THEN** the only difference is one inserted `title_en: <title>` line directly after `title:`; `mode`, `created`, comments and key order are unchanged

#### Scenario: Unsafe title is refused
- **WHEN** `set` is given a value that `yaml.safe_load` would not read back as the same string (e.g. contains `: ` or starts with a quote)
- **THEN** the script exits non-zero and the file is not modified

#### Scenario: Unknown change name is refused
- **WHEN** `set` is given a change name with no `.spec.yaml` under `spec/changes/`
- **THEN** the script exits non-zero and no file is created or modified

#### Scenario: Idempotent re-run
- **WHEN** `set` is run twice with the same change and title
- **THEN** the file ends up with exactly one `title_en` line holding the latest value
