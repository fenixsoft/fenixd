# Security and privacy

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

In the Fenix loop, push approval is left to a human while agents handle the intermediate steps in between; data lands in the project directory, in the user directory, or goes out to the configured model gateway. This page explains where these boundaries are and what is assumed about the runtime user and permissions.

## Guarding against self-approval

The intermediate steps of the Fenix loop, including plan review, implementation and verification, code review, and verdict, are all handled by agents, but one design line runs through every mechanism: **an agent cannot approve its own work and cannot trigger a push itself**.

### The only manual push gate

After a SPEC reaches the `done` state it is not merged and pushed automatically; it must go through manual approval via `/fenix-approve`, and [step 5](../getting-started/01-quick-start.md#5-approve-and-push-fenix-approve) of the quick start has the hands-on instructions. Approval is controlled by `gates.approve_mode`, which **defaults to `manual` in code**, meaning every push needs your explicit approval. This is the only gate in the whole flow that an agent cannot get around: the daemon side has no channel for an agent to trigger a push, and the approval signal can only come from a human running `/fenix-approve`.

### Half-steps for humans inside the loop

Besides the push gate, the framework shapes several key points as automated proposal + human confirmation:

| Mechanism | Default behavior | Configuration key |
| --- | --- | --- |
| Push approval | A done SPEC must be approved by a human before it is pushed | `gates.approve_mode` (default `manual`) |
| Draft promotion | Under `manual`, a SPEC draft must be reviewed and promoted by a human | `gates.promote_mode` (default `auto`, adjustable) |
| Plan review gate | A drafted plan is first vetted by the review agent; a rejection freezes it pending a human verdict | `gates.spec_review` (see [Governance and safeguards](07-governance-safeguards.md#spec-proposal-review-gate)) |

The full list of these mechanisms is in [Governance and safeguards](07-governance-safeguards.md), which covers the gate escape hatches and the freeze mechanism, plus the boundaries of automatic recovery. The point is this: **escape hatches only change how automated the framework's internal flow is, and no configuration lets an agent skip push approval**.

### Traceability of code changes

Every change the implementation agent makes happens on an isolated branch in a dedicated git worktree, and before the merge-back to the main tree a regression gate and a conflict precheck stand in the way. The complete process of every run, including each tool call and each message, lands in the jsonl files under `.fenix/runs/` for audit; see the [Files and data map](../reference/10-artifacts.md). When something goes wrong you can roll back at branch granularity, and automation never touches the unprotected direct-edit path.

## Where data lands and what is sensitive

### Project level (`<project root>/.fenix/`)

| Location | Content | Sensitivity |
| --- | --- | --- |
| `STATE.md` | The state of every SPEC | Low (titles and state metadata) |
| `runs/*.jsonl` | Complete run process records (prompts, tool calls, results) | **High** (contains copies of repository content such as code snippets and error output) |
| `logs/` | daemon runtime logs | Medium (paths, states, and error details; no identity records) |
| `config.yaml` | Project configuration | Low (no secrets; secrets live at the user level) |
| `help_feedback.jsonl` | Help center feedback (document path / verdict / optional text / timestamp) | Low, **no user identity information** (the help center has no login state), and it only lands on the local disk and is never sent out |
| Runtime surfaces such as `admin_alerts.json` | Alert and disposition records | Medium (contains alert evidence references) |

The framework writes the whole of `.fenix/` into the project's `.gitignore` at initialization, so the runtime directory never enters the repository and cannot leak with the code repository.

### User level (`~/.fenix/`)

| Location | Content | Sensitivity |
| --- | --- | --- |
| `config.yaml` | User-level global configuration, including the **LLM Provider apikey** | **High** (plaintext secret; file permissions follow the runtime user's defaults) |
| `update/status.json`, `audits.jsonl` | Auto-update status and audit | Low |
| Provider isolation directories | Session records of roles bound to a Provider | **High** (same as run records, isolated in per-role directories) |

### Handling sensitive data

- The apikey in `~/.fenix/config.yaml` and the content copies in `.fenix/runs/` should never enter any backup or sync channel unless you explicitly accept their exposure.
- When troubleshooting, before you paste run jsonl or log fragments into an external service, remember that they contain your repository's code.

## Data boundary of external model calls

Fenix itself **talks only to the LLM gateway**, plus the GitHub Release query for auto-update, and has no other telemetry or outbound channel.

### Data that leaves the machine

Every agent turn the framework dispatches, whether implementer, reviewer, verifier, or judge, sends **prompts and tool results** to the model gateway you configured. That includes the task brief and the repository code snippets that get read, along with test output, build output, and error logs. **Repository content that takes part in the automated loop leaves this machine to the extent the agent reads it and reaches the LLM service you configured**. The data boundary is decided by the Provider you choose, meaning the gateway address and the account:

- Roles not bound to a Provider go through the default channel, that is, the existing login or gateway configuration from when you installed the harness;
- Roles bound to a Provider go to the corresponding gateway per the assignment in [Configuration reference · llm](../reference/09-config.md#llm), and multiple roles can be spread across different accounts or vendors to isolate quota and failure domains;
- Switching Provider does not change the fact that repository content is sent to that gateway; it only changes **who receives it**.

### Data that stays local

- Help center feedback is only appended to the local `.fenix/help_feedback.jsonl`, with no upload of any kind.
- The Dashboard API binds only to `127.0.0.1`, serving on the machine's loopback interface without going through the external network; remote access requires a tunnel you set up yourself.
- The auto-update check only queries the public metadata of GitHub `releases/latest`, preferring anonymous access; for a private repository it falls back to credentials already on the machine, used **read-only with no token written to disk**, and no local data is uploaded; see [Self-update troubleshooting](../runbooks/13-self-update.md).

## Runtime user and permission assumptions

| Aspect | Assumption |
|------|------|
| Single machine, single runtime user | Fenix Harness runs as an ordinary user, either as a systemd user service or as a foreground process. The filesystem permissions it needs are read and write on each project directory, `~/.fenix/`, the framework directory, and the worktree base directory `worktree.base_dir`; it does not require root and performs no privilege escalation |
| git credentials come from the host | merge-back and push use the runtime user's existing git credential chain, that is, the credential helper or SSH key; the framework stores no git credentials of its own |
| Dashboard has no login state | The help center and every Dashboard API have no authentication; safety comes from binding to 127.0.0.1 only, so **do not expose port 8787 directly to an untrusted network**. For remote access, use a channel you trust, such as an SSH tunnel |
| API path protection | File-reading endpoints for documents, images, and the like have a double defense of a character-set whitelist plus a `resolve()` ownership check, and reject directory traversal. This is an implementation detail; for you as a user, it means the framework's file-reading surface is confined to declared directories such as `docs/help/` |

## Related documents

- [Governance and safeguards](07-governance-safeguards.md) — every safeguard mechanism and the scheduling governance numbers, including approval, promotion, and review gates, plus budgets and circuit breakers
- [Core concepts · LLM Provider isolation](../getting-started/02-concepts.md#llm-provider-isolation) — how Provider isolation works and the directory layout
- [Configuration reference · llm](../reference/09-config.md#llm) — Provider assignment and the secret configuration keys
- [Files and data map](../reference/10-artifacts.md) — the complete list of where each kind of data lands
- [Quick start](../getting-started/01-quick-start.md) — where to handle push approval, the only manual gate, hands-on
