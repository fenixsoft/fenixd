# Cost and budgets

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page gives token magnitude references for fast-track and full, explains how to set up budget alerts and the related configuration keys, and shows how to estimate a budget from your project's own measured data and how to apply stop-loss when costs run away.

## Spending magnitude

You can see spending directly in several places in the Dashboard: the Token usage card on the Overview page shows the total and average for the last 20 SPECs with consumption; the SPEC detail page shows that SPEC's cumulative input/output tokens, the locally priced cost, and a cost label on each run node in the timeline (when model prices are configured); and the output of `/fenix-process <spec-name>` has a cost section too. The "incremental tokens for this chain" figure in the verification report only counts the verification chain's increment (mainly the planning and scenario design stage) and does not represent the SPEC's total spend.

Budgets and alerts are computed on **cumulative input tokens** (including the cache read and cache write sub-items; output tokens are listed separately and do not count toward the budget ratio). The table below gives **magnitude ranges** compiled from this repository's own usage samples:

| Mode | Typical input token magnitude | Typical end-to-end duration | Main cost drivers |
|------|----------------------|----------------|--------------|
| fast-track | Millions to tens of millions (a single Agent call completes implementation and verification, commonly around several million to ten million; a large task surface or several fixes within the run can reach the tens of millions) | Minutes to half an hour (commonly 6–46 minutes in this repository) | All input/output within one call; no separate planning or separate verification chain |
| full | Commonly tens of millions (the increment of the verification chain's planning stage alone is often several million to tens of millions, and the total is higher once implementation and fix rounds are stacked on) | Hours (depending on the number of verification scenarios, retries, and fix rounds) | Stacked calls; verification retries, fix rounds, and spawned fixes are the main amplifiers |

> **Measured figures, and they vary by model**: the above are magnitude ranges, not a quote. Across the archived verification reports in this repository, the incremental-tokens-for-this-chain statistic has a median of about 3.3M, ninety percent within 14M, and long chains can reach the 44M range (that figure mainly covers the verification chain's planning and scenario design consumption, not implementation runs); it only tells you roughly which order of magnitude to expect. Actual spending varies with the model and context length and is also affected by the number of verification scenarios and fix rounds, and per-token prices differ by orders of magnitude between models, so this page does not pin down amounts. To convert to money, you first need to configure Provider billing prices, then read the Dashboard's locally priced result.

A note on the numbers: for models routed through the default gateway, the returned usage may be all zeros, so cumulative tokens and cost showing 0 on the Dashboard is a data shape, not a collection fault; such roles also cannot trigger accurate token budget alerts. To meter certain roles and set budgets for them, you can assign them a direct Provider in `agents.models` and verify the `model@provider` actually driving them on the SPEC timeline (see [Configuration reference · llm](../reference/09-config.md#llm)).

## Setting up budget alerts

The three thresholds are built in (80% / 95% / 100%) and the ratios cannot be changed individually; what you can set is the budget cap `agents.token_budget_millions` (unit: millions of input tokens; set it to 0 to turn off budget checks). It is a project-level threshold, and the ratio is computed against each SPEC's own cumulative input tokens.

![The Budget tab of the settings page: the token budget, the implementation attempt budget, and related keys](../../images/08-settings-token.png)

You can set it in either of the following ways:

- In the Dashboard, open Config → Budget, change Token budget, and save;
- Edit the `agents` section of `.fenix/config.yaml` directly; the hot reload takes effect about 30 seconds after saving.

For the key's default value, value range, and how it takes effect, see [Configuration reference · agents](../reference/09-config.md#agents).

| Cumulative usage as a share of budget | Alert level | What you will see |
|----------------|--------|--------------|
| 80% | warning "budget 80% reminder alert" | One entry in the alert records; each SPEC fires only once at this level |
| 95% | major "budget 95% nearly full alert" | Enters the manual pending queue with three disposition options: acknowledge / freeze as stop-loss / raise the budget; when a single round's consumption jumps from below 80% past 100%, this level is still sent in the same round as a follow-up, so a jump never passes silently |
| 100% | warning "budget 100% alert" | One entry in the alert records; each SPEC fires only once at this level |

None of the three alert levels freezes a SPEC automatically; the disposition is up to you. After you receive the 95% major alert, the alert disposition offers the following choices:

| Disposition | Effect |
|------|------|
| Acknowledge | Confirms the consumption is as expected; only closes this alert and does not change the SPEC state |
| Freeze as stop-loss | Freezes the SPEC immediately (entering `blocked` + freeze marker), stops automatic dispatch, terminates running agents, and preserves the scene so you can continue after unfreezing |
| Raise the budget | Doubles `agents.token_budget_millions` (written to the project-level configuration) and resets the three alert markers, so a later run up to the new threshold alerts again |

If you want automatic convergence near the budget rather than a reminder only, you can also set `agents.token_conserve_ratio` in the `agents` section (a decimal between 0 and 1; unset means off): once that ratio is reached, the judge rerun allowance is compressed and the next verification round converges to the failed scenarios and their prerequisite/downstream chains, with results outside the subset carried over from the previous full report. For this key's validation and governance details, see [token budget governance](../../../../spec/knowledge/domains/cost-observability/token-budget-governance.md); for the configuration conventions of the same section, see [Configuration reference · agents](../reference/09-config.md#agents).

## Related budget keys at a glance

When you want to cap other runaway surfaces, the following keys can help. Their defaults, ranges, and how they take effect are all governed by the [Configuration reference · agents](../reference/09-config.md#agents), and this page does not repeat the numbers:

| What you want to cap | Configuration key | What you can expect |
|------------|--------|------------------|
| Implementation attempts | `agents.impl_run_budget` | Once the cap is reached the SPEC enters `blocked` with an alert to a human, and is no longer re-dispatched automatically |
| Per-SPEC token cap | `agents.token_budget_millions` | Triggers the three alert levels above; no automatic freeze |
| Total runs per day | `agents.daily_run_limit` | Dispatch stops once the daily cap is reached, and the count resets the next UTC day |
| Turns per run | `agents.max_turns` | A single Agent call is terminated once it exceeds the turn cap |
| Per-run timeout and extension | `agents.run_timeout_seconds` / `agents.timeout_supervision` | After the timeout, liveness decides whether to extend or terminate |
| Early stop-loss for stalled runs | `agents.run_stall_budget_enabled` / `agents.run_stall_budget_stalls` / `agents.run_stall_budget_window_minutes` | When on, a run that keeps stalling within the observation window is terminated early with the scene preserved |

## Estimating cost

1. **Anchor on measured data from similar SPECs**: run a few fast-track / full SPECs normally first, and read the total and average for the last 20 SPECs with consumption on the Dashboard's Token usage card; open a SPEC detail page to see a single SPEC's cumulative tokens, locally priced cost, and the cost of each run on the timeline; you can also use `/fenix-process <spec-name>` to see the cost section.
2. **Configure billing prices before reading amounts**: on the Models tab of the Dashboard settings page, turn on Enable billing in a Provider card and fill in the four unit prices for the models under that Provider (Input / Output / Cache Read / Cache Creation, in $/1M tokens); this is equivalent to `llm.providers[].billing` in `.fenix/config.yaml` (`enabled` + `prices[]`, see [Configuration reference · llm](../reference/09-config.md#llm)). Amounts are computed only from the locally configured prices; when prices are not configured or billing is off it shows "Cost unavailable" and never fakes a $0.00.
3. **Set the budget from measurements**: the three thresholds are fixed, so set `agents.token_budget_millions` near the per-SPEC stop-loss line you can accept, so that the 95% major alert shows up before things truly run away. As an illustration: if similar full SPECs measure mostly 10–20M and the most you can accept is 30M, set the budget at the 30–40M range and the 95% level lands at about 29–38M. Do not copy someone else's default; re-evaluate whenever the model, the number of scenarios, or the number of fix rounds changes.
4. **Tell normal retries from runaway**: fix rounds caused by repeated failures, idle spinning on timeout extensions, and several fixes for the same root cause running in parallel are the most common amplifiers. Shorten the failure loop first, then consider raising the budget; for the specific symptoms and what to do, see [FAQ item 3](../runbooks/12-faq.md#3-abnormal-token-consumption).

## Stop-loss when costs spiral

Start with [FAQ item 3: burning money fast (abnormal token consumption)](../runbooks/12-faq.md#3-abnormal-token-consumption), and follow symptom → root cause → disposition to pin down whether it is repeated verification failures, idle spinning on extensions, or parallel fixes. The usual stop-loss entry points:

| What you want to do | Entry point | Effect |
|------------|------|------|
| Stop one SPEC right now | Freeze on that SPEC's row in the Dashboard (for the procedure see [FAQ item 9](../runbooks/12-faq.md#9-manual-takeover-of-a-spec) and [Freeze and unfreeze](../getting-started/03-lifecycle.md#freeze-and-unfreeze)) | Enters `blocked` + freeze marker, immediately terminates running agents, and preserves the scene; unfreeze after you have dealt with it to continue |
| Apply stop-loss straight from an alert | The Freeze as stop-loss disposition option on the 95% major alert on the Ops page | Freezes the SPEC and stops automatic dispatch; you can also choose Raise the budget or Acknowledge instead |
| Let stalled runs stop their losses automatically | `agents.run_stall_budget_enabled` with its companions `agents.run_stall_budget_stalls` and `agents.run_stall_budget_window_minutes` (see the [Configuration reference](../reference/09-config.md#agents) and [run stop-loss](07-governance-safeguards.md#run-stop-loss-run-stall-budget)) | A run that keeps stalling unproductively within the observation window is terminated proactively with a WIP checkpoint written, instead of being dragged along on timeout extensions |
| Cut down idle spinning on timeout extensions | Lower `agents.timeout_supervision.max_extensions` or set it to 0 (see the [Configuration reference · agents.timeout_supervision](../reference/09-config.md#agentstimeout_supervision)) | Terminates earlier after the timeout instead of extending several times |
| Cap repeated implementation and re-dispatch | `agents.impl_run_budget`, `agents.max_retries` (see the [Configuration reference](../reference/09-config.md#agents)) | Turns to `blocked` once the budget or retry cap is reached, and hands over to a human |
| Check whether fix rounds are going in circles | Look at the re-verification count, failure screenshots, and report under `.fenix/verify-progress/<spec>/` (see the [Verification system](05-verification.md)) | The fix loop has a round-count circuit breaker; confirming the root cause or a contract problem is more effective than keep raising the budget |

## Related documents

- [Troubleshooting](../runbooks/12-faq.md) — symptom → root cause → disposition for burning money fast, manual takeover, and common failures
- [Configuration reference](../reference/09-config.md) — budget and billing keys, plus the timeout and run stop-loss keys
- [Governance and safeguards](07-governance-safeguards.md) — the full semantics of the three kinds of budgets, timeout liveness supervision, and run stop-loss
- [Dashboard handbook](08-dashboard.md) — the Token usage card and SPEC details on the Overview page, the Budget and Models tabs of the settings page, and the Ops page
- [Files and data map](../reference/10-artifacts.md) — where verification artifacts, alerts, and run records are stored
- Implementation and figure details (for maintainers): [cost observability and amount display](../../../../spec/knowledge/domains/cost-observability/cost-observability.md), [token budget governance](../../../../spec/knowledge/domains/cost-observability/token-budget-governance.md)
