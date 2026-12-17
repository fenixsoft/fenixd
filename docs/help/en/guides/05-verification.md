# Verification system

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page explains each stage and artifact of the verification pipeline, the verdict categories and where each one leads, and it covers scenario freezing and reuse across rounds, the env exemption handshake, the lightweight fastlane, judge gate governance, and where to start troubleshooting when a SPEC gets stuck in verification.

## The three-step pipeline

![The verification pipeline in three columns, plan, execute, and verdict: the plan column produces the scenario list, the execute column produces report.json, and the verdict column sorts the outcome into four categories (pass, fail with a complete report, blocked-env, inconclusive); the evidence chain (screenshots, assertion attribution, classification) runs through all three columns, and the verdict column is highlighted as the gate](../../diagrams/en/verify-pipeline.svg)

The framework orchestrates the whole pipeline, which divides into planning, execution, and verdict. The planning stage reads the verify.yaml contract and produces the test_scenarios.json scenario list. The execution stage prepares the build, starts the instance under test, points every scenario address at that instance, then runs the scenarios one by one to collect evidence, which takes the form of screenshots, command output, and HTTP response bodies, and finally produces the verification report report.json. The verdict stage applies the gate: it first checks that the application is reachable and the report is complete, then concludes with verified or bug-found. As for timing, the framework **triggers scenario planning in parallel** as soon as the SPEC enters `ready`, which means scenarios are designed concurrently, in flight alongside the implementation lane, and the artifact is tagged `parallel_plan.json`. Planning does not wait for `implemented` to run serially; by the time implementation finishes, the scenario list is usually ready.

## The verify.yaml contract

`<project root>/.fenix/verify.yaml` is committed with the repository and declares how to build, how to start, and when the instance counts as ready. The verification pipeline runs these declarations in order before every verification round:

```yaml
# Optional: build steps, so the served artifacts include the latest merged implementation
# (install dependencies before building: when package.json gains a dependency, the main tree's node_modules is one step behind)
prepare:
  - run: npm install --no-audit --no-fund
    cwd: core/dashboard/static
  - run: npm run build
    cwd: core/dashboard/static

# Optional: how to start the instance under test (falls back to config commands.start)
serve:
  kind: static                  # static = built-in static server; command = a long-running service command
  root: core/dashboard/static

# Optional: readiness probe (defaults to probing the root path, expecting 200, waiting 60 seconds)
ready:
  url: /#/overview
  expect: 200
  timeout: 60
```

**The BASE_URL rule**: the framework **rewrites every** verification scenario URL to the address of this round's instance under test. Whatever address the planner generates, scenarios always hit the freshly built instance, which rules out testing stale artifacts at the root.

Where the instance under test is built is decided by `static_scope`. The default value `main` builds and serves it in the main tree; set it to `worktree` to build the service inside a dedicated serving worktree, fully isolated from the main tree.

For the preflight check on contract gaps, the serve consistency check, and the drafting rules from a maintainer's perspective, see [verify contract preflight](../../../../spec/knowledge/domains/verify-pipeline/verify-contract-preflight.md).

## Multi-kind verification

Verification is not browser-only. Each scenario picks a `kind` based on the deliverable it covers; this is a scenario-level field that defaults to `web`. Each kind is executed by its own runner, with the following division of labor:

| kind | Deliverables it suits | Scenario steps | Assertion forms |
|------|------------|----------|----------|
| **web** | Pages / interactions / visuals | DOM steps such as `navigate` / `click` / `type` | Element presence, interaction availability, content correctness, layout integrity (Playwright) |
| **cli** | Commands / scripts / files written to disk | `run` (command/cwd/env/stdin/timeout) | `exit_code` / `file_exists` / `output_match` / `file_content` / `json_output` / `dir_contains` |
| **api** | HTTP endpoints | `http_request` / `sse_connect` | `status_code` / `json_path` / `response_header` / `body_contains` / `json_schema` / `latency_under` / `sse_event_*` |

When choosing a kind, page or interaction deliverables map to `web`, HTTP endpoint deliverables map to `api`, and command or script deliverables map to `cli`. For mixed deliverables, split scenarios by deliverable and give each its own kind, and chain data ordering across kinds with `depends_on`. **Stop making do with a web scenario that navigates to an endpoint and checks JSON text with a `text_contains` assertion.** Do not mix step types within a single scenario. The step and assertion vocabularies of each kind are the authoritative source for the associated vocabulary; see [multi-kind scenario model](../../../../spec/knowledge/domains/verify-pipeline/multi-kind-scenario-model.md).

The layering semantics are the same across kinds. A failed layer 1/3 assertion is always a bug; a failed layer 4 assertion such as `latency_under` only counts as a warning and needs to be judged in context. CLI/API has no layer 2, because interaction availability is a DOM concept.

CLI and API also have rules of their own. A non-zero exit code in cli does not fail the step, since that is the normal expectation when testing error paths, and the `exit_code` assertion settles it. The `run` step injects `FENIX_VERIFY_BASE_URL` / `FENIX_VERIFY_PORT` automatically, with framework values taking precedence. In api, `as` names a response, assertions refer to it through the `response` field, and the default is the most recent response. The framework rewrites the URL origin of `http_request` / `sse_connect` in full and keeps the path. For both kinds the evidence takes the form of command output and HTTP response bodies, **so having no screenshot is a legitimate form**, subject to the same 64KB truncation rule; the `screenshots` / `visual_results` of a CLI/API scenario report are always empty lists.

**Pure CLI deliverables need no serve**. The contract shape is inferred automatically from the scenario set: a pure `cli` scenario set skips serve/ready and does not fall back to `commands.start`; with web/api scenarios present, serve must be valid or `commands.start` must serve as the fallback, and when both are missing the acceptance check reports an error and sends the SPEC back to plan.

## Scenario freeze and reuse across rounds

The planner **designs the verification scenario list `test_scenarios.json` exactly once**. Once it passes acceptance it is frozen and written to `.fenix/verify-progress/<spec>/test_scenarios.json`. **From then on, no matter how many times verification is re-entered, whether it is a re-verification after a send back, a fix round, or a retry, the frozen scenarios are reused directly and scenarios are never redesigned**. The rule exists for two reasons: a single round of planner design costs hours and tens of millions of tokens, and that should be paid once. More important, it keeps measuring with the same ruler, so whether a fix worked is always judged against the same set of standards.

Changes to the frozen set happen only through the following channels.

1. **admin verdict**: when the frozen file is corrupted, or when a fix adds interactive elements and opens a coverage gap, the framework does not reschedule automatically. Instead it escalates a scenario plan dispute to call in the admin, who either extends the scenarios or declares the element display-only;
2. **manual reset**: deleting the frozen file approves a redesign, and the next verification round goes through the full planner design flow;
3. **contract version migration**, which runs automatically: frozen set entries carry a `contract_version` stamp, currently v2, which requires every web scenario to include a `navigate` step. When an old set at a lower version is loaded, the framework migrates it automatically by synthesizing the missing `navigate` step from the instance address and inserting it first, then writes the set back with the new version stamp. When the step cannot be synthesized, that scenario is marked for rescheduling, and if the whole set is outdated the framework falls back to a redesign. None of this needs human intervention.

For details on freezing, migration, and remedying old sets, see [verification scenario freeze](../../../../spec/knowledge/domains/verify-pipeline/verify-scenario-freeze.md) and [frozen scenario schema migration](../../../../spec/knowledge/domains/verify-pipeline/frozen-scenario-schema-migration.md).

### Parallel scenario planning and parallel_plan.json

Scenario design can also run in parallel, meaning several scenario planning tracks design at the same time. Parallel progress and arbitration are recorded in `.fenix/verify-progress/<spec>/parallel_plan.json`; the entry state machine is dispatched → completed / failed / cancelled / frozen, and once every entry has settled it converges to consumed. When one track fails, its half-finished output is quarantined: the scenario file is renamed with a `.parallel-discarded` suffix and tagged discarded, leaving room for a later retry, so an incomplete scenario set is never consumed as the frozen set. For design details, see [parallel scenario planning](../../../../spec/knowledge/domains/verify-pipeline/parallel-scenario-planning.md).

## The four verdict categories and the evidence chain

Before the gate concludes `verified`, evidence is classified according to the following table:

| Category | Meaning | Where it goes |
|------|------|------|
| **pass** | Every scenario passed | → verified → done |
| **fail + complete report** | A scenario failed and the verification report has evidence | → bug-found (fix loop) |
| **blocked-env** | Environment unreachable / build failed (not a product defect) | → not judged bug-found; goes through the two-level exemption handshake: the level-one criterion (the whole batch blocked-env before judge) is judged inconclusive and enters automatic re-verification; the level-two criterion (every assertion attributed to env after judge) is intercepted before the judge verdict is adopted and never lands as verified (the first hit escalates and halts for a human); an exemption takes effect only through the admin-granted STATE exemption |
| **inconclusive** | Insufficient evidence (a re-verification round where the whole batch is blocked-env or every assertion is attributed to env) | → automatically returns to implemented and dispatches a new attempt; once the re-verification count reaches `verify_engine.inconclusive_max_attempts` (default 2) or the escalation threshold `verify_engine.inconclusive_escalate_attempts` (default 4), it writes the `inconclusive_loop` SIGNAL to call the admin and then stops to wait for a human (when the failure signature matches the previous round, it escalates early without waiting for the count) |

> The key anti-false-positive mechanism: **a build failure or an unreachable environment is never judged bug-found**, which prevents "verification did not happen" from being treated as "verification found a defect" → spawning a bogus fix → burning tokens on a fix cascade.

For the evidence criteria of each verdict category, see [verdict evidence taxonomy](../../../../spec/knowledge/domains/verdict-adjudication/verdict-evidence-taxonomy.md) and [verdict result integrity](../../../../spec/knowledge/domains/verdict-adjudication/verdict-result-integrity.md).

## env exemption and the admin handshake

If verification keeps stalling in testing for several rounds with no product defect, the SPEC keeps returning to implemented for a new verification round, or you receive an inconclusive loop escalation alert asking for a human decision, an environment-class failure has usually triggered the exemption mechanism. Environment-class failures means blocked-env and insufficient evidence, and the exemption defense against them has two levels.

Level one takes effect before judge. When every scenario in the batch is blocked-env and there is no fail or error, the round produces no verdict; it is recorded as inconclusive and returns to implemented to dispatch a new verification attempt. Level one and level two share the same re-verification count: until the count reaches its cap, re-dispatch is silent. The cap is set by `verify_engine.inconclusive_max_attempts`, default 2. When the count reaches the cap, reaches the escalation threshold `verify_engine.inconclusive_escalate_attempts`, default 4, or the failure signature matches the previous round, meaning there is no new information, it escalates early, writes the inconclusive_loop signal, and pauses automatic re-verification.

Level two makes an attribution assertion after judge and before the verdict is adopted. When there is no product-bug / test-defect attribution, no flaky or unknown attribution, and there is an assertion-level attribution classified as env, the framework **intercepts verified and escalates to a halt on the first hit**, writes the inconclusive_loop signal to call in a human, and stops re-verifying automatically. The human can grant an environment exemption, revise the scenarios and re-verify, fix the environment by hand and re-verify, or give up. When the assertion does not hold, including when there is a flaky attribution, the verdict takes effect as usual.

An exemption that releases an inconclusive loop takes effect from the admin-granted spec-level STATE exemption, that is, the environment exemption list; the loop is released once the list covers every env-failed scenario. When there is no STATE exemption, the framework falls back to the existing DISPOSITION release records in AdminStore, which must pass a handshake freshness check: the release record must have been created after this round's inconclusive_loop signal, and stale releases are not reused. Once a release is adopted, this round's report.json gets an `admin_disposition_backlink` backlink that records the signal type, the disposition id, and a summary of the action, for audit reconciliation.

When verified seems stuck at implemented with repeated re-verification, it is usually not an infinite loop. Check the inconclusive_loop signal under `.fenix/verify-progress/<spec>/` and the corresponding admin disposition record first; once a valid release lands, the next verification round proceeds normally.

For the full handshake rules, freshness rules, and fallback boundaries, see [verdict env exemption and the admin escalation chain handshake](../../../../spec/knowledge/domains/verdict-adjudication/verdict-env-exemption-handshake.md) and [inconclusive loop escalation](../../../../spec/knowledge/domains/verdict-adjudication/inconclusive-loop-escalation.md).

## Verification report and the fix loop

Verification artifacts live under `.fenix/verify-progress/<spec>/`. The summary in report.json records the total number of scenarios along with the counts of passed, failed, warning, and error; scenarios records each scenario's kind, verdict, failure message, and evidence, where the evidence for web scenarios is screenshots and for CLI/API scenarios is command output and HTTP response bodies. verification-report.md summarizes defect root causes in Markdown.

After a verification failure the SPEC enters `bug-found`, spawns a fix branch, and is verified again after the fix. The fix loop has a three-round circuit breaker: when the same defect fails verification 3 rounds in a row, the SPEC is automatically blocked and handed to a human, which prevents burning money without limit on a defect that will not fix. Before the freeze lands there is also an **in-flight fix mutual exclusion check**: per spec, it checks whether the impl lane's bug-found send-back chain impl run or the code-fix lane's fastlane run still has an in-flight fix run, judged alive by the live child process tree and worktree activity. If any is in flight, the freeze is **deferred** for this scan cycle, leaves an escalation-freeze-deferred trace, and accumulates spec-level deferral rounds, with the count recorded in STATE; the in-flight child processes are not killed. Only when runs are still in flight after ≥2 consecutive deferred scan cycles does the freeze land by force, and the freeze error notes "in-flight fix wait exceeded (deferred N rounds)". Once an in-flight run reaches a terminal state, the next scan cycle resumes the normal judgment: on failure or timeout the freeze lands as usual; on success the verification result refreshes the failure surface and the gate resolves on its own under the new result. The deferral count resets when the freeze lands or verification passes, and a forced landing after exceeding the limit also counts as the freeze landing.

For the report structure and field semantics, see [verification report](../../../../spec/knowledge/domains/verify-pipeline/verification-report.md).

## fastlane: the lightweight lane for minor defects

If verification failed on only 1 scenario, the fix merged quickly and only a few scenarios were re-verified instead of a full-round re-verification, fastlane was at work. Mechanically, minor defects allow code-fix to fix directly in the main tree plus a subset re-verification, skipping the full pipeline. Admission requires all of the following:

1. the number of failed scenarios = 1;
2. the judge attribution affects ≤ 3 files, and when the impact list cannot be read it conservatively falls back to a full round;
3. there are no disputed findings markers; this check favors leniency over false positives, and a missing marker is treated as undisputed.

Re-verification scope = the failed scenario ∪ its `depends_on` prerequisite chain ∪ the downstream affected chain, with both chains expanded recursively; scenarios not actually run keep the previous round's conclusion with their source annotated. After 2 consecutive fastlane failures it falls back to a full verification round, which prevents circling inside the small lane. Every admission/fallback decision is recorded in `.fenix/verify-progress/<spec>/fastlane_decision.json`. fastlane only waives the full verification round; **it does not waive code-review or the deliverable gates**, and their failures count toward the verification failure rounds just the same.

The execution root of a subset re-verification must contain the fix. The fix lives on the fastlane fix branch, so a subset re-verification that runs in the main tree would never see it and would spin in place structurally. So when this round has an accepted fix, meaning the code-fix run succeeded, and the fix branch is visible, the execution root of the subset re-verification for pure web/api sets and cli snapshots switches to the **instance built from the fix branch**: the instance under test is built and probed inside the fix worktree, and cleanup of the fix worktree is delayed until the re-verification reaches a terminal state, so the instance stays reachable throughout the re-verification window; the snapshot baseline for the cli subset is likewise cut from the fix branch tip. When the fix branch is present but the instance cannot be provided, for example because the contract is missing or the build fails, the re-verification runs in the main tree, backstopped by the accepted re-verification idling stop-loss described below.

When a subset re-verification fails, the framework first reconciles the fix branch merge-back status against execution root visibility, using `git merge-base --is-ancestor`. When the branch is on record, the fix has not been merged back, and this round's execution root does not contain the fix, for example because the fix worktree was cleaned up externally, it is judged as accepted re-verification idling: this round's re-verification conclusion does not constitute a verdict on the fix, **no failure ledger entry is appended, it does not count toward the escalation gate's losing streak, and it does not trigger an escalation freeze**. It records a diagnostic signal and defers; the signal is written to `fastlane_decision.json` with stage `reverify-idle-deferred`, and the SPEC stays in bug-found until the periodic scan judges it again. When the fix is visible in the execution root and it still fails, the count and escalation proceed as usual.

For the admission, subset re-verification, and idling stop-loss rules, see [minor defect fastlane](../../../../spec/knowledge/domains/code-fix-lane/minor-defect-fastlane.md).

## judge gate governance and the verdict cache

When a SPEC raises a `judge_rerun_cap` escalation to a human, or is blocked with a message that judge re-adjudication exceeded its limit, the budget governance of judge re-adjudication is at work. judge re-adjudication is bounded by budgets at two levels: within a round and per spec.

Within one verification round, judge is actually dispatched at most 2 times; beyond that dispatching stops and the case escalates to a human. Evidence enrichment runs at most once per round and does not count as an actual dispatch, and a fast-track hit that reuses an existing verdict is not counted again either. The spec-level budget covers the whole SPEC lifecycle with at most 5 judge re-adjudications; past the limit the SPEC becomes blocked and goes to a human. The count freezes once it reaches the cap and is not reset by a restart.

The verdict cache persists judge conclusions by fingerprint in `.fenix/verify-progress/<spec>/verdict_cache.json`; when a fix round hits the same fingerprint, the existing conclusion is injected directly and the re-verification scope is trimmed, and PASS conclusions enter the cache as well. A failed cache write does not affect the flow.

For budget and adjudication governance details, see [judge rerun governance](../../../../spec/knowledge/domains/verdict-adjudication/judge-rerun-governance.md) and [verdict cache re-verification](../../../../spec/knowledge/domains/verdict-adjudication/verdict-cache-reverify.md).

## Defenses against false failures

False failures are the biggest source of wasted tokens in the verification chain. Fenix sets up the defenses listed below against them:

| Defense | What it does |
|------|------|
| Application reachability gate | Application unreachable and every scenario failed → not judged verified (stops stale artifacts from sneaking through) |
| Report completeness gate | Report missing / scenario results missing → blocks progression to bug-found |
| blocked-env is not judged a bug | Build/environment problems do not trigger a fix cascade |
| BASE_URL rewrite | Scenarios always hit the fresh instance |
| Readiness probe | Scenarios start running only once the instance is usable |
| Late verifier result discard | A verification result that arrives after the SPEC has left testing is discarded outright and never overwrites the terminal state (the same across the three branches bug-found / verified / process failure); when verified lands, the queue entry is removed and the in-flight verification run cancelled at the same time, so a stale result never leaks into the next round |
| Per-test timeout gate | A hard gate on individual pytest cases: a global 10-second signal hard limit per case (`pytest.ini` carries the machine-readable timeout verdict); a case that genuinely needs longer must be registered as a timeout-allowlist exemption in tests/timeout-allowlist.yaml (three fields, nodeid + timeout_seconds + reason, mechanically checked by the timeout gate test; there is no config to relax the global threshold) |

For details on these defenses, see [verification environment sanity gate](../../../../spec/knowledge/domains/verify-pipeline/verify-environment-sanity-gate.md) and [late verification result terminal discard guard](../../../../spec/knowledge/domains/verify-pipeline/verify-late-result-terminal-guard.md).

## infra failure budget exemption

If verification fails for several rounds because of infrastructure problems such as the build environment, dependency installation, or a port in use, yet the SPEC is not frozen by the three-round circuit breaker the way a product defect would freeze it, and its run budget is not deducted repeatedly, the infra failure budget exemption is at work. Verification failure rounds judged infra do not count toward the three-round circuit breaker's freeze decision, and the freeze count only resets to zero when verification passes; the budget of the corresponding verification run is refunded idempotently, and the same run is never refunded twice. Before the freeze decision lands there is also the in-flight fix mutual exclusion check: if either the impl lane's bug-found send-back chain impl run or the code-fix lane's fastlane run is in flight, landing is deferred for this scan cycle, and after ≥2 consecutive deferred cycles it lands by force with a wait-exceeded annotation; see the section "Verification report and the fix loop" above. infra rounds never entered the freeze count to begin with, so the deferral semantics do not change the infra exemption. STATE.md exposes observation fields such as the infra failure count, the number of infra rounds excluded from the freeze, and the idempotent refund list. For the budget semantics see the "Three kinds of budget" section of [Scheduling and governance rules](07-governance-safeguards.md); for the cheap retry lane see [verification preparation failure infra-retry](../../../../spec/knowledge/domains/verify-pipeline/verify-infra-retry.md).

## Integration verification

Mechanical verification is pure zero-LLM assertion and cannot prove that a feature works as expected on a real Windows workstation. Integration verification adds **real workstation rounds** within the SPEC lifecycle: each verification round has exclusive use of a playgroup container workstation with an endpoint name of the form `iv-<spec>-<round>`, destroyed at the end of the round, and parallel rounds share nothing. An LLM agent lane works through the integration scenario list and operates Windows for real, using `playgroup exec/drive`, with scenario verdicts, the operation JSONL trace, and progress visible throughout.

Setting `integration_verify: true` in the SPEC directory's `.spec.yaml` requests integration verification; the field accepts booleans only, an invalid value fails the drafted→ready promotion precheck, and SPECs that do not declare it behave exactly as before. Once mechanical verification has fully passed, a declaring SPEC **does not land in done directly**: it automatically transitions `verified → integrating` and starts the first integration verification round.

The round lifecycle is independent of the SPEC state, `running → passed | failed | stopped`, and the ledger lands in `.fenix/iv/<spec>/<round>.json`. The gate semantics depend on the SPEC's current state:

- An active round while the SPEC is `integrating` is a **gate round**. Once every scenario verdict is pass and the container has been destroyed, the SPEC resumes the existing post-pass flow, and the done decision and push process are unaffected. If any verdict is fail, the SPEC transitions to `bug-found` and goes back to the implementation-side fix lane; a new round starts automatically after the fix loop re-verifies, and done is unreachable while the fix loop is open.
- A round that is terminated, whether the user stops it from the dialog or the agent session times out, **is not judged a failure**: the SPEC stays in `integrating` with done still blocked, and you resume from "Re-trigger integration verify" in the dialog footer; the trigger source is recorded as user re-trigger, and that round is a gate round.
- A done/pushed SPEC can start an **extra round** manually from the detail page: it affects neither the existing done conclusion nor past rounds, and the result appears on the timeline only as an additional record. An extra round is not a gate round, and a failure does not roll the state back.

The integration scenario list is taken first from the Integration scenarios section declared inside the SPEC tasks/design; when nothing is declared, the deliverable smoke list is used, and the dialog meta bar notes the source. A single scenario that keeps failing after retrying up to the limit is judged fail and the reason is recorded. When no workstation is present, meaning the playgroup probe misses, the round is immediately recorded as an infra failure with the reason workstation not installed; no container is created and the other lanes are unaffected. For the observation surfaces such as timeline nodes, the round dialog, and the VNC live view, see the [Dashboard handbook](08-dashboard.md).

## Where to view verification results

| Entry | Where |
|------|------|
| Dashboard | The "Verification Report" tab on the SPEC detail page |
| CLI | `/fenix-process <spec-name>` → verification report |
| Files | `.fenix/verify-progress/<spec>/report.json`, `verification-report.md`, `screenshots/` (web failure screenshots; CLI/API evidence is in the report's assertion details) |

![The Scenario results tab on the SPEC detail page: assertions, steps, and evidence for each scenario (English UI)](../../images/01-spec-scenarios.png)

## Related documents

- [Lifecycle and state machine](../getting-started/03-lifecycle.md) — verified/bug-found transitions and the escape hatch
- [Scheduling and governance rules](07-governance-safeguards.md) — the fix loop's three-round circuit breaker
- [Files and data map](../reference/10-artifacts.md) — the verify-progress directory layout
- [Troubleshooting](../runbooks/12-faq.md) — what to do when verification keeps failing
