# Design rationale

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page explains why Fenix shapes the SPEC, the state machine, and the verification and approval flow the way it does, and which problem each choice solves. Each design choice first describes what goes wrong without the mechanism, then Fenix's approach and its price, so that when you hit a snag you can tell whether to change the requirement, change the configuration, or hand it to a person.

## SPEC as the source of truth

When a requirement exists only in chat history, it has no fixed shape: the implementer, the verifier, and the human each proceed by their own understanding, and there is nothing to review afterwards. Fenix freezes the requirement, design, tasks, and acceptance spec into `proposal.md`, `design.md`, `tasks.md`, and `specs/<capability>/spec.md` under `spec/changes/<name>/`; the implementer reads it and gets to work, the verifier derives scenarios from it, and you track it in the Dashboard and `/fenix-process`. Chat is only the drafting process; the files on disk are the trackable, reviewable, archivable source of truth, and every later stage goes by the files.

## State machine

When several Agents retry over and over, vague labels like "in progress" and "failed" do not tell a person which stage it is stuck at, nor does the program know who to dispatch next. Fenix manages the lifecycle of every SPEC with 11 explicit states and one legal transition table; the status you see on the list page or in `/fenix-status` is the only basis for what the framework can do next. Every status change passes transition validation, an illegal jump cannot be written, and there is no bypass outside the transition table.

## Independent verification and the evidence chain

An agent that wrote the code reporting "done and tested" on its own is unreliable, and looking only at whether tests pass makes it hard to tell a product defect from a broken environment. After implementation, an independent verifier starts the real instance under test and runs every scenario: web scenarios leave screenshots, command-line and HTTP scenarios leave command output and response bodies, and the gate judge then delivers a verdict from the scenario results and the per-assertion attribution evidence. On failure, the scenarios, assertions, and evidence go back together for a fix; an unreachable environment or a failed build is not treated as a product defect and does not start a fix loop.

## Budgets and the circuit breaker

Once an Agent falls into a loop of fixing something that never gets fixed and retrying, time and tokens burn without limit, and people often find out only when the bill arrives. Every SPEC has an implementation attempt budget `agents.impl_run_budget`, a token budget `agents.token_budget_millions`, and a daily run limit `agents.daily_run_limit`, layered with a retry limit, a consecutive-failure circuit breaker, and timeout supervision. When a limit is hit, dispatch stops automatically and the SPEC moves to `blocked` or an alert is raised, handing the decision of whether to keep spending back to you.

## A single human push gate

If a fully automated pipeline needs human confirmation at every stage, automation degenerates into manual work; if it pushes code to the remote unattended, the team finds it hard to trust the delivery cadence. By default Fenix stops only once, before the push after verification has passed and the SPEC has entered `done`, so you can review the diff with `/fenix-approve` and decide whether to push; every other stage advances automatically. To get involved earlier, switch draft promotion to `gates.promote_mode: manual`, or freeze the SPEC and handle alerts at any time.

## fast-track does not fall back to full on failure

fast-track exists to be faster and cheaper; if one failure silently switched it to full, the cost would suddenly double, the cadence would change, and you would no longer know whether the mode you chose still counted. An ordinary fast-track failure therefore does not fall back to full; failure retries and recovery stay on the fast-track path, and whether a complete loop is worth it should be decided when the SPEC is filed. Only when the framework determines that the fallback of independent verification is needed does it explicitly upgrade to full, for example when commits have been produced but no verification verdict was obtained; the upgrade reason is recorded on the SPEC.

## Freezing terminates running runs

When you want to stop a running SPEC, merely blocking the next dispatch leaves the already running agent writing code, changing files, and burning tokens, so the "pause" you get is fake. Freezing in the Dashboard moves the SPEC to `blocked` and stops dispatch, and at the same time immediately terminates every agent running under that SPEC; before termination, uncommitted changes are preserved as a WIP checkpoint and the branch record is kept. After unfreezing, if the branch has unmerged commits the work continues on the same branch, and otherwise it starts from an ordinary redispatch; you neither have to kill processes by hand nor worry about something still running in the background after the freeze.

## Files are the state

If the state lives only in memory or in some service, then as soon as the process stops or the machine crashes you no longer know how far the SPEC got, you cannot audit it with familiar tools, and multi-process collaboration easily produces two contradictory truths. Fenix persists all key state as files in the project directory: the SPEC in `spec/changes/<name>/`, status and metadata in `.fenix/STATE.md`, the verification contract in `.fenix/verify.yaml`, run records in `.fenix/runs/`, and configuration in `.fenix/config.yaml`. You can look at them directly with an editor, git, and search tools, and the daemon can recover from the files after a restart. The flip side is that these files are the source of truth: editing them by hand directly affects the framework's judgment, so understand the consequences first.

## Further reading

- [Core concepts and architecture](02-concepts.md) — The loop, modes, and terminology
- [Lifecycle and state machine](03-lifecycle.md) — The 11 states and recovery paths
- [Verification system](../guides/05-verification.md) — Scenarios, verdicts, and the evidence chain
- [Governance and safeguards](../guides/07-governance-safeguards.md) — Budget, circuit breaker, and recovery rules
- For mechanisms and implementation details, see the [knowledge source of truth index](../../../../spec/knowledge/index.md)
