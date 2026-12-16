## Deliverables

```yaml
- path: scripts/backfill_spec_title_en.py
  kind: new
- path: tests/test_backfill_spec_title_en.py
  kind: new
- path: spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md
  kind: modify
- path: spec/changes/add-chain-signal-buckets/.spec.yaml
  kind: modify
- path: spec/changes/add-framework-i18n-zh-en/.spec.yaml
  kind: modify
- path: spec/changes/add-integration-verify/.spec.yaml
  kind: modify
- path: spec/changes/add-iv-workstation-flavors/.spec.yaml
  kind: modify
- path: spec/changes/add-payload-authoring-and-verify-wip-isolation/.spec.yaml
  kind: modify
- path: spec/changes/add-playgroup-integration/.spec.yaml
  kind: modify
- path: spec/changes/docs-claims-tests/.spec.yaml
  kind: modify
- path: spec/changes/docs-impact-declaration/.spec.yaml
  kind: modify
- path: spec/changes/docs-sync-gates/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-adjudication-choice-coverage-and-stale-nudge/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-api-stall-blindzone-closeout-signal/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-api-stall-request-detail/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-code-fix-chain-terminal-registration/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-code-review-429-fanout-throttle/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-daemon-errors-provider-chain-exemption/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-freeze-inflight-repair-mutex/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-plugin-regression-whitelist/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-review-lane-text-turn-convergence/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-run-stall-budget-warning/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-run-terminal-artifact-salvage/.spec.yaml
  kind: modify
- path: spec/changes/evo-add-spec-draft-lint-precheck/.spec.yaml
  kind: modify
- path: spec/changes/evo-alert-disposition-closure-linkage/.spec.yaml
  kind: modify
- path: spec/changes/evo-code-fix-no-test-system-exemption/.spec.yaml
  kind: modify
- path: spec/changes/evo-code-fix-wave-precommit-gate/.spec.yaml
  kind: modify
- path: spec/changes/evo-code-review-subagent-429-throttle/.spec.yaml
  kind: modify
- path: spec/changes/evo-code-review-writeoff-coverage-enforcement/.spec.yaml
  kind: modify
- path: spec/changes/evo-distill-retry-ledger-terminal-exit/.spec.yaml
  kind: modify
- path: spec/changes/evo-escalation-terminal-supersede-coverage/.spec.yaml
  kind: modify
- path: spec/changes/evo-evolution-item-retention-pending-quota/.spec.yaml
  kind: modify
- path: spec/changes/evo-fix-fastlane-reverify-repair-visibility/.spec.yaml
  kind: modify
- path: spec/changes/evo-fix-knowledge-anchor-shorthand-resolution/.spec.yaml
  kind: modify
- path: spec/changes/evo-fix-timelib-guard-red-streak/.spec.yaml
  kind: modify
- path: spec/changes/evo-knowledge-anchor-inline-shorthand-resolution/.spec.yaml
  kind: modify
- path: spec/changes/evo-knowledge-audit-pending-consumption/.spec.yaml
  kind: modify
- path: spec/changes/evo-knowledge-audit-reminder-frequency-decay/.spec.yaml
  kind: modify
- path: spec/changes/evo-lane-probe-steady-noise-governance/.spec.yaml
  kind: modify
- path: spec/changes/evo-persist-stray-tracked-registry/.spec.yaml
  kind: modify
- path: spec/changes/evo-provider-failure-selfheal-signatures/.spec.yaml
  kind: modify
- path: spec/changes/evo-repair-lane-credential-probe-fix/.spec.yaml
  kind: modify
- path: spec/changes/evo-stall-signal-archive-scan-reconciliation/.spec.yaml
  kind: modify
- path: spec/changes/evo-stray-escalation-claim-closeout/.spec.yaml
  kind: modify
- path: spec/changes/evo-stray-wip-escalation-claim-closeout/.spec.yaml
  kind: modify
- path: spec/changes/evo-test-infra-gitignore-convergence/.spec.yaml
  kind: modify
- path: spec/changes/evo-untracked-stray-content-claim/.spec.yaml
  kind: modify
- path: spec/changes/expand-help-docs-coverage-ux/.spec.yaml
  kind: modify
- path: spec/changes/fix-dashboard-page-load-performance/.spec.yaml
  kind: modify
- path: spec/changes/fix-help-center-delivery/.spec.yaml
  kind: modify
- path: spec/changes/fix-verify-loop-convergence/.spec.yaml
  kind: modify
- path: spec/changes/remove-image-read-guards/.spec.yaml
  kind: modify
- path: spec/changes/restructure-help-docs-ia/.spec.yaml
  kind: modify
- path: spec/changes/revise-help-page-layout/.spec.yaml
  kind: modify
- path: spec/changes/rewrite-help-docs-for-users/.spec.yaml
  kind: modify
```

## 1. Backfill script

- [x] 1.1 Create `scripts/backfill_spec_title_en.py` with subcommands `list`, `set <name> <title>` and `verify`. `list` prints every `spec/changes/*/.spec.yaml` whose `title_en` is missing or empty (one name per line). `set` inserts or replaces the `title_en` line directly after the `title:` line (append at end of file when no `title:` line exists) and writes every other byte back unchanged; it refuses a title that `yaml.safe_load` would not read back as the same string and exits non-zero without touching the file; an unknown `<name>` (no matching `spec/changes/<name>/.spec.yaml`) likewise exits non-zero without creating or touching any file. `verify` enumerates the active set through the `spec/changes/*/.spec.yaml` files (an active change is a directory under `spec/changes/` that contains a `.spec.yaml`; prototype-only strays without one, e.g. `redesign-command-center-ledger/`, are not part of the set) and exits 0 only when every one of them has both `title` and `title_en`, printing the checked count.
- [x] 1.2 Add `tests/test_backfill_spec_title_en.py` covering, on temporary fixture trees: insertion after `title:`, append when `title:` is absent, replacement of an existing `title_en`, idempotent re-run, refusal of YAML-unsafe values with the file left untouched, refusal of an unknown change name, `list` output for a straggler, and `verify` exit codes for complete and incomplete sets.

## 2. Author English titles for the active set

- [x] 2.1 Run `python3 scripts/backfill_spec_title_en.py list` and record the output (expected: every pre-existing active change; SPEC-A and this SPEC are already complete and must not appear).
- [x] 2.2 For each listed change, read its `proposal.md` (and `design.md` when the proposal is ambiguous) and author an English title that says what the change does, 5-80 characters, YAML plain-scalar safe; write it with `python3 scripts/backfill_spec_title_en.py set <name> "<title>"`. Do not transliterate the kebab-case name word by word, do not edit any other file, and do not touch files under `spec/archive/`.
- [x] 2.3 Re-run `list` (must be empty) and `verify` (must exit 0 and report the full active count) before writing the result file.

## 3. Knowledge page

- [x] 3.1 In `spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md`, extend the "存量回填" rule with one sentence stating that English titles for the active set were backfilled by this SPEC and that `scripts/backfill_spec_title_en.py verify` is the audit command, and append one provenance line referencing `add-english-titles-for-active-specs`. Do not bump `rev` (SPEC-A owns the bump).
