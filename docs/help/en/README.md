# Fenix Help Center

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page is the entry point of the help center: first pick a route by the kind of task in front of you, then open a specific document from the reading paths or the full table of contents. This documentation set is written for people who develop with the Fenix framework and does not assume you know anything about its internals. Whether you are submitting a requirement, checking progress, approving a push, or troubleshooting, you only need to know which document to read and what to do, and the entries below cover each case. The examples throughout this documentation set use a fictional application called Team Bookmark Wall: members submit links, titles, and tags on an intranet page, the list filters by tag, and duplicate links are rejected.

![The real page of the Team Bookmark Wall sample app: submission form, tag filter, and bookmark list (English UI)](../images/01-app-wall.png)


## Choosing a route

| What you have | Where to go |
|---|---|
| First contact with Fenix, nothing installed yet | Read [Quick install](getting-started/22-install-quick.md) first, then run `/fenix-setup` to initialize after installing; to run through the whole flow right away, continue with [Quick overview](getting-started/01-quick-start.md) and [First SPEC tutorial](getting-started/23-first-spec-tutorial.md). |
| An obviously small change (a wording tweak, a small bug fix, one parameter) | You can change it directly, or take the lightweight lane: create a SPEC with `/fenix-new` and choose `--fast-track` (or accept the fast-track suggestion during clarification); read [Scenario: make a small change](scenarios/30-make-a-small-change.md) first. |
| A clear small feature | Describe the requirement with `/fenix-new` and go through full mode; for a walkthrough see [Scenario: build from a conversation](scenarios/31-build-from-a-conversation.md) and [First SPEC tutorial](getting-started/23-first-spec-tutorial.md). |
| A one-line idea that is still vague | Hand the raw sentence to `/fenix-new` and answer its questions during clarification; read [Scenario: build from a conversation](scenarios/31-build-from-a-conversation.md) first. |
| An existing prototype (design mockup or high-fidelity page) | Use `/fenix-prototype` to generate an annotatable prototype and iterate until it is approved; once approved, the prototype becomes the UI constraint for implementation; read [Scenario: turn a prototype into a product](scenarios/32-turn-a-prototype-into-a-product.md) and [UI annotation](guides/16-prototype-annotation.md) first. |
| An existing codebase | Onboard the project with `/fenix-setup` first (prepare `verify.yaml`, the project conventions, and the knowledge index), then create the first SPEC; see [Scenario: onboard an existing codebase](scenarios/33-onboard-an-existing-codebase.md). |
| A SPEC that is stuck, or a running SPEC you want to change | Run `/fenix-process <spec-name>` first to see progress and the blocking point; to pause, change the plan, or resume, follow the freeze, unfreeze, and resume instructions in [Lifecycle and state machine](getting-started/03-lifecycle.md), and match symptoms against [Troubleshooting](runbooks/12-faq.md). |
| You want to know what it costs | See the cost magnitudes and three-tier budget alerts in [Cost and budgets](guides/26-cost-and-budgets.md); to adjust budget keys, look them up in [Configuration reference](reference/09-config.md). |

![The project ledger rows on the Dashboard overview page, filtered to the Bookmark Wall project (English UI)](../images/01-overview.png)

When in doubt, compare against [Walk through three routes](scenarios/34-walk-through-three-routes.md) to see the actual time and artifacts of a fast-track small change, a full-mode SPEC, and the first SPEC on an existing project.

## Reading paths

**New user onboarding** (about 30 minutes to build a complete mental model):

1. [Quick install](getting-started/22-install-quick.md) — Install the environment and verify it with `/fenix-status`.
2. [Quick overview](getting-started/01-quick-start.md) — Run the end-to-end flow from initialization to delivery with 2 commands.
3. [First SPEC tutorial](getting-started/23-first-spec-tutorial.md) — Work through the complete tutorial with Team Bookmark Wall.
4. [How it works](getting-started/02-concepts.md) — The loop, mode selection, terminology, and the decisions you make.
5. [Lifecycle and state machine](getting-started/03-lifecycle.md) — See the 11 states and the legal transitions clearly, and know what it means when a SPEC sits in a given state.
6. [Design rationale](getting-started/24-why-fenix-works-this-way.md) — The reasoning behind each design choice.

**Operations and troubleshooting** (go from the symptom straight to the root cause):

1. [Troubleshooting](runbooks/12-faq.md) — Look up root causes and dispositions by symptom.
2. [Logging](reference/11-logs.md) / [Files and data map](reference/10-artifacts.md) — Determine which log and which state file to read.
3. [Lifecycle and state machine](getting-started/03-lifecycle.md) — Check the state machine to see where it is stuck and how to recover.
4. [Governance and safeguards](guides/07-governance-safeguards.md) — Tell which mechanism is intercepting and what threshold is behind it.
5. [Configuration reference](reference/09-config.md) — Find the key to adjust and its default.
6. [Get help](runbooks/27-get-help.md) — When self-diagnosis does not solve it, ask for help with the information on the checklist attached.

## Table of contents

### Getting started

| # | Document | One-line summary |
|---|------|-----------|
| 01 | [Quick overview](getting-started/01-quick-start.md) | Run the end-to-end flow from initialization to delivery in 5 minutes |
| 02 | [How it works](getting-started/02-concepts.md) | The four-step loop, mode selection, the decisions you make, the four Agent groups at a glance, and the glossary |
| 03 | [Lifecycle and state machine](getting-started/03-lifecycle.md) | What each of the 11 states means, legal transitions, freeze, and cancel hold |
| 22 | [Quick install](getting-started/22-install-quick.md) | Two quick install paths, Linux and Windows, and the verification gate |
| 23 | [First SPEC tutorial](getting-started/23-first-spec-tutorial.md) | The complete tutorial for your first SPEC with Team Bookmark Wall |
| 24 | [Design rationale](getting-started/24-why-fenix-works-this-way.md) | The problem each design choice targets and the reasoning behind it |
| 25 | [Meet the agents](getting-started/25-meet-the-agents.md) | Meet every kind of Agent in four groups: execution, review, guard, evolution |

### Scenarios

| # | Document | One-line summary |
|---|------|-----------|
| 30 | [Small change scenario](scenarios/30-make-a-small-change.md) | Which small changes need no SPEC and which should go fast-track |
| 31 | [From conversation to requirement](scenarios/31-build-from-a-conversation.md) | Turn a discussion into `/fenix-new` input and answer the clarification questions |
| 32 | [From prototype to product](scenarios/32-turn-a-prototype-into-a-product.md) | Produce a prototype, iterate on annotations, and use the approved prototype to constrain implementation |
| 33 | [Onboarding an existing codebase](scenarios/33-onboard-an-existing-codebase.md) | What to prepare before `/fenix-setup`, and how to write verify.yaml from scratch |
| 34 | [Route walkthrough](scenarios/34-walk-through-three-routes.md) | Real walkthroughs of three routes: fast-track, full, and the first SPEC on an existing project |
| 35 | [Post-delivery maintenance](scenarios/35-after-push.md) | Archiving, knowledge backfill, retrospective metrics, and filing evo suggestions as SPECs |

### Guides

| # | Document | One-line summary |
|---|------|-----------|
| 05 | [Verification system](guides/05-verification.md) | The three-step pipeline, the verify.yaml contract, and the send-back rules |
| 07 | [Governance and safeguards](guides/07-governance-safeguards.md) | Safeguard mechanisms (lint, gates, guards, self-healing, alerts) and the scheduling and governance numbers |
| 08 | [Dashboard handbook](guides/08-dashboard.md) | The six-page panel, SPEC operations, and the ops entry points |
| 16 | [UI annotation](guides/16-prototype-annotation.md) | Two browser annotation channels: prototype confirmation (fenix-prototype) and page debugging (fenix-ui-debug) |
| 17 | [Security and privacy](guides/17-safety-privacy.md) | Self-approval prevention and the governance loop, sensitive data on disk, the boundary of external model calls, runtime permission assumptions |
| 20 | [Best practices](guides/20-best-practices.md) | SPEC granularity and splitting, how to write acceptance criteria, knowledge backfill discipline, common anti-patterns |
| 21 | [Windows test workstations](guides/21-playgroup-workstation.md) | Optional workstation consumption: skill probing semantics, the unified CLI, the Dashboard panel, and soft-link registration |
| 26 | [Cost and budgets](guides/26-cost-and-budgets.md) | The cost magnitude of one SPEC, three-tier budget alerts, and where to stop the burn |

### Reference

| # | Document | One-line summary |
|---|------|-----------|
| 04 | [CLI guide](reference/04-cli.md) | The 9 `/fenix-*` commands in detail |
| 09 | [Configuration reference](reference/09-config.md) | Quick lookup of common keys, the full key reference, and merge rules |
| 10 | [Files and data map](reference/10-artifacts.md) | Where to find STATE.md, runs, and logs |
| 11 | [Logging](reference/11-logs.md) | The purpose, format, rotation, and archiving of each log |
| 14 | [Knowledge source of truth](reference/14-knowledge-atlas.md) | Knowledge page schema, the distillation, health-check, and backfill lanes, and the index-first consumption discipline |
| 18 | [API reference](reference/18-api-reference.md) | The complete Dashboard HTTP API (paths, methods, parameters, response codes) |

### Runbooks

| # | Document | One-line summary |
|---|------|-----------|
| 12 | [Troubleshooting](runbooks/12-faq.md) | Symptom, root cause, disposition, including model chain removal, throughput and drain tuning, and the review lane watchdog |
| 13 | [Auto-update troubleshooting](runbooks/13-self-update.md) | Diagnosing failed updates and manual recovery after an interruption |
| 15 | [Switching the dsh execution channel](runbooks/15-dsh-harness-runbook.md) | Runbook for switching the agent execution channel to dsh and back to claude |
| 19 | [Upgrade and migration](runbooks/19-upgrade-migration.md) | Version upgrade steps and rollback, data and config migration, handling breaking changes |
| 27 | [Reporting problems and getting support](runbooks/27-get-help.md) | The three-tier path of checking first, asking next, filing an issue last, and the information to attach |

### Appendix

| Document | One-line summary |
|------|-----------|
| [Changelog](../CHANGELOG.md) | Major changes that affect what help center readers do or how terms are defined, one entry per line (newest first) |

> **Changelog**: Major changes that affect what help center readers do or how terms are defined are logged in reverse date order in the [Changelog](../CHANGELOG.md) (newest first). Skim it before upgrading.

> **Code is the source of truth**: The code in the repository is the only source of truth for how Fenix behaves. The comments in `.fenix/config.template.yaml` are aligned with the code defaults, and the values actually in effect are those in the project's `.fenix/config.yaml` (keys that are not set use the code defaults). For keys whose semantics are easy to confuse, see the [Configuration reference](reference/09-config.md#template-values-vs-code-defaults).
