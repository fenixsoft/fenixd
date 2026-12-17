# Best practices

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page collects the practical conclusions already laid out in the concepts, knowledge source of truth, and governance pages, covering SPEC granularity, how to write acceptance criteria, and knowledge backfill discipline. Each item gives only the conclusion and a pointer, without repeating the details of the originals.

## SPEC granularity and splitting

**Each SPEC solves exactly one problem, and that problem can be verified independently**. The granularity criterion is the verification surface, not line count: can this requirement be accepted with a clear set of scenarios? When splitting, refer to the two points below.

For requirements that cross modules or pages or introduce a new mechanism, split them into a skeleton first, coverage later sequence: the leading SPEC lands the structure, later SPECs extend it, with each phase filed as its own SPEC and accepted round by round.

A small point change, with ≤ 1 module touched, no UI or data migration, and ≤ 3 expected verification scenarios, suits fast-track, which saves an independent verification round and costs fewer tokens; everything else goes through the standard full loop. For the four-criteria test and the tiering mechanism, see [Core concepts · modes](../getting-started/02-concepts.md#execution-modes-compared). When in doubt, follow the `/fenix-new` assessment, and do not squeeze a complex requirement into fast-track to "save tokens". Failure recovery still follows the fast-track path, and a complex requirement has no independent verification as a backstop on that path.

When you see the following warning signs, split: the task list has more than ten items with no dependencies between them; the acceptance criteria contain "etc." or "and related"; one SPEC changes product code, documentation, and infrastructure at the same time.

## Writing acceptance criteria

Acceptance criteria are what the verification chain designs scenarios from: the verifier derives scenarios from them and the judge delivers verdicts on them, so the core of writing them is **decidability**.

| Point | Explanation |
|------|------|
| Write behavior, not implementation | "After clicking X, Y appears" is decidable; "improve the experience of Y" is not. Scenario-based acceptance converts directly into verification scenarios in verify.yaml; see the [Verification system](05-verification.md) |
| Give observable anchors | For UI requirements, name the clickable element and the expected rendering; for API requirements, give the path and the expected response shape. For the endpoint list, see the [API reference](../reference/18-api-reference.md) |
| Give numbers explicitly or point to the single source | For acceptance involving thresholds, timeouts, or budgets, write the exact number, or point to "whatever the default of configuration key X is". The same value written in several places is a key target of the anti-decay checks and is watched by the docs lint sentinel mechanism; see [Governance and safeguards](07-governance-safeguards.md#safeguard-mechanisms) |
| Keep the deliverables list in sync | The Deliverables section of tasks.md lists the files this change delivers, and the wrap-up guard reconciles against it, so do not forget to register documentation deliverables. For the declaration and ownership arbitration mechanism, see the [Files and data map](../reference/10-artifacts.md#spec-artifacts-and-deliverables-declaration-section) |

## Knowledge backfill discipline

Reusable conclusions reached while troubleshooting, filing, or implementing should flow back into the knowledge source of truth instead of staying scattered in session memory. For the full mechanism, see the [Knowledge source of truth](../reference/14-knowledge-atlas.md); the discipline comes down to the following.

| Point | Explanation |
|------|------|
| What goes in | Business rules that hold steadily across SPECs, threshold semantics, and where implementations and guards live |
| What stays out | One-off troubleshooting processes, the error codes of the moment, retired designs |
| How to submit | Drop conclusions worth keeping into the `spec/knowledge/_inbox/` candidate area, where the distillation pipeline writes them back as capability pages; when the directory does not exist, do not submit and do not create it yourself |
| Symmetry on the consuming side | Before starting a troubleshooting, filing, or implementation task, read `spec/knowledge/index.md` first to see which domain it hits, that is index-first; do not read everything just for the sake of the process |
| An accompanying action | When you change a mechanism, update the corresponding capability page in the same change. "Documentation matches code" is a surface watched by mechanical checkers; the existence of code symbols referenced by knowledge pages is within docs lint's scope, and drift shows up at the test gate |

## Common anti-patterns

| Anti-pattern | Symptom | Correction |
| --- | --- | --- |
| The all-in-one SPEC | Dozens of tasks and a verification surface spanning several modules; one implementation round burns a large amount of tokens and the verification scenarios cannot be written concretely | Split by impact into a skeleton + coverage sequence; keep each round's acceptance surface decidable |
| Undecidable acceptance criteria | Wording like "improve the experience" or "more robust"; the verifier cannot design scenarios and the judge cannot deliver a verdict | Write behavior and observable anchors, and give numbers explicitly or point to the configuration's single source |
| Numbers written twice | The same value (a cooldown, a budget cap) is written out in several documents, and one place gets missed when it changes | Converge the value on a single-source document and link to it everywhere else (watched by the sentinel checker, see [Governance and safeguards](07-governance-safeguards.md)) |
| Knowledge pages used as a changelog | Capability pages pile up "what was fixed on which day" narratives | Narratives belong in the provenance section of the archived SPEC; capability pages hold only the rules currently in force |
| Bypassing the approval gate | Expecting the loop to push automatically, or configuring an escape hatch for convenience | Push approval is the only manual gate (`gates.approve_mode` defaults to manual), see [Security and privacy](17-safety-privacy.md#guarding-against-self-approval); close an escape hatch as soon as the temporary use is over |
| Squeezing complex requirements into fast-track | A requirement that only happens to have no UI goes through the lightweight lane, then retries repeatedly after failure with no independent verification as backstop | Tier it by the four-criteria test (see [Core concepts](../getting-started/02-concepts.md#execution-modes-compared)); when in doubt, go full |
| Troubleshooting conclusions never flow back | The same kind of problem gets troubleshot by hand over and over | Distill it into the `_inbox/` candidate area so that the next index-first pass hits it |

## Related documents

- [Core concepts and architecture](../getting-started/02-concepts.md) — how mode tiering and Agent role division work
- [Knowledge source of truth](../reference/14-knowledge-atlas.md) — the full mechanism of the write-back pipeline and index-first discipline
- [Governance and safeguards](07-governance-safeguards.md) — the single source for the numbers behind gates, budgets, and circuit breakers
- [Verification system](05-verification.md) — how acceptance criteria turn into verification scenarios
