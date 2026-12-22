# Reporting problems and getting support

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This page explains the order to follow when you run into a problem: which documents to check first, which commands to run to gather the scene information, where to file an issue, and what to attach.

## Level 1: Check the docs

Many problems are already covered by the FAQ and the reference pages. Check in the order below and you can usually locate the answer in two or three minutes:

| Your problem | Read this first | What to focus on |
|--------------|----------|------------|
| A SPEC is stuck in `ready`, keeps getting sent back, burning money fast, has merge conflicts, or fails verification repeatedly | [Troubleshooting](../runbooks/12-faq.md) | Go through the entries by "symptom → root cause → disposition"; for fast burn go straight to [entry 3](../runbooks/12-faq.md#3-abnormal-token-consumption) |
| What a state means, which state can go back to which, how to recover from freeze/unfreeze | [Lifecycle and state machine](../getting-started/03-lifecycle.md) | Each state explained, the full legal transition table, [Freeze and unfreeze](../getting-started/03-lifecycle.md#freeze-and-unfreeze), daemon restart recovery |
| Where the logs are, which log records what, how to read them | [Logging](../reference/11-logs.md) | Overview, the purpose of each kind of log, [Troubleshooting entry quick reference](../reference/11-logs.md#troubleshooting-entry-quick-reference) |
| Where a file is (STATE, run records, reports, screenshots) | [Files and data map](../reference/10-artifacts.md) | Project root directory, STATE field explanations, [Where to look when something goes wrong](../reference/10-artifacts.md#where-to-look-when-something-goes-wrong) |
| What a configuration key means, its default value, when a change takes effect | [Configuration reference](../reference/09-config.md) | Common key quick reference, the full key grouping table, template values that differ from code defaults |
| How to use a `/fenix-*` command or an ops subcommand | [CLI guide](../reference/04-cli.md) | The purpose and output of the 8 `/fenix-*` skills, the `bin/` helper scripts |
| What a panel, button, or hint in the UI is | [Dashboard handbook](../guides/08-dashboard.md) | Panel by panel across the five pages, the SPEC detail page, the [Help page](../guides/08-dashboard.md#help-page) |
| Service deployment, self-update, upgrade and migration | [Auto-update troubleshooting](13-self-update.md), [Upgrade and migration](19-upgrade-migration.md); the full deployment manual is `docs/install.md` in the repository | Stage checklists and rollback steps for each scenario |

Tip: the help center supports in-site search and navigation by grouped table of contents (see [Dashboard handbook · using the Help page itself](../guides/08-dashboard.md#help-page)); typing an error keyword or a configuration key name usually lands directly on the right section.

## Level 2: Self-diagnosis

Before asking a colleague, the project maintainer, or filing an issue, finish the self-diagnosis steps below. Most problems can be located at this stage; even when they cannot, these materials spare the other side from asking follow-up questions about your project, SPEC, and run.

### Check the overall state and a single SPEC's state

| Entry point | What to look at |
|------|--------|
| `/fenix-status` | Run it in a Claude Code session; it prints a one-sentence overall verdict, each SPEC's state and active details, and a daemon and alert summary. Confirm first whether the daemon is running, whether anything is `blocked` / frozen, and whether a budget is close to its cap |
| `/fenix-process <spec-name>` | Shows the detailed progress of a given SPEC, including tasks.md progress, attempt budget, verification verdict, run history, cost, and timeline |
| Dashboard | The overview page for the global picture; from the project page, open a SPEC's detail page for the "Run timeline", "Scenario results", "Bug list", "Failure screenshots", "Hook", and other tabs; the ops log page for the evidence and disposition records of alerts |

### Look at the state files and logs directly

Run all of the following commands in the project root; replace `<spec-name>` with your SPEC's name and `<run-file>` with the file name you found in the previous step. On Windows you can replace `tail -n 100 <file>` with `Get-Content -Tail 100 <file>`.

```bash
# 1. Show the SPEC's whole entry in STATE.md (status / error / frozen / budget counters, etc.)
grep -n -A 40 '^### <spec-name>' .fenix/STATE.md

# 2. Find the SPEC's most recent run records (a finished run may already have been moved to archive/)
ls -t .fenix/runs/*<spec-name>*.jsonl 2>/dev/null | head -n 5
ls -t .fenix/runs/archive/*<spec-name>*.jsonl 2>/dev/null | head -n 5

# 3. Show the last few events of that run
tail -n 30 .fenix/runs/<run-file>.jsonl

# 4. Show the tail of the daemon's main log (structured log, times in UTC; earlier rotated files are in the same directory)
tail -n 100 .fenix/logs/fenix-harness.log

# 5. When the daemon keeps restarting or will not come up, also look at the supervisor lifecycle log
tail -n 100 .fenix/logs/supervisor.log
```

### The three kinds of core information to attach

| Information | Where to get it | How to share it |
|------|----------|--------|
| **STATE entry** | The `### <spec-name>` section in `.fenix/STATE.md` | Copy the whole section (keep fields such as `status`, `error`, `frozen`, `priority`, run references, and budget and token counters) |
| **run jsonl path** | The most recent related record in `.fenix/runs/` (or `.fenix/runs/archive/`) | Give the path relative to the project root and attach the final-state line or the last 20–30 events; for what prefixes such as `impl-` / `verify-` / `planner-` mean, see [Logging · naming rules](../reference/11-logs.md#naming-rules) |
| **daemon log tail** | `.fenix/logs/fenix-harness.log`; for restart problems add `.fenix/logs/supervisor.log` | Paste only about 50–100 lines around the failure time; do not just write "the log has errors" |

Supplementary information speeds things up: the local or UTC time the problem occurred (log timestamps are UTC), the alert ID and signal type on the Dashboard, the relevant screenshot or scenario report paths (`.fenix/verify-progress/<spec>/`), and the full output of `/fenix-status` and `/fenix-process <spec-name>`.

> Privacy reminder: `.fenix/runs/*.jsonl` and the logs may contain repository code snippets, paths, and command output; before sending them anywhere outside, mask API keys, gateway addresses, intranet domain names, and sensitive business content. For the full list of sensitive surfaces see [Security and privacy](../guides/17-safety-privacy.md#where-data-lands-and-what-is-sensitive).

## Level 3: File an issue

When the docs and self-diagnosis cannot explain it, or you are sure you have hit a framework defect, a documentation error, or want a new feature, file it in the framework repository's GitHub Issues. The feedback channel is [fenixsoft/fenix-harness Issues](https://github.com/fenixsoft/fenix-harness/issues) (repository `fenixsoft/fenix-harness`, consistent with the "Contributing" section of the repository root README). Feature suggestions can also be filed as issues describing the idea; the framework's own evolution goes through the same loop, and you can also open a proposal directly in a session on the framework repository with `/fenix-new`.

When you file, write it up clearly per the checklist below. Attach whatever materials you can:

| Item | What to write |
|----|--------|
| Expected behavior | What you expected the system to do |
| Actual behavior | What actually happened, including the error text, alert type, how long the symptom lasted, or how often it reproduces |
| SPEC name | The full `<spec-name>` (for example `fix-login-retry`), and whether it has been archived |
| State | The `status` in STATE, whether it is `frozen`, the `error` summary, and the current stage |
| Steps to reproduce | Which command or Dashboard action you started from, in what order you operated, and at which step it went wrong |
| Docs and logs already checked | Which help pages you read, which self-diagnosis commands you ran, key log or run file paths |
| Environment (optional) | Framework version (the `VERSION` in the framework root or the `/fenix-status` output), operating system, `agent.harness` (`claude` or `dsh`), model and Provider (masked) |

You can copy the template below directly:

````markdown
### Expected behavior

### Actual behavior

### SPEC name

### State
- status:
- frozen:
- error summary:

### Steps to reproduce
1.
2.

### Docs and logs already checked
- Docs:
- Self-diagnosis commands: `/fenix-status`, `/fenix-process <spec-name>`
- STATE entry:
- run jsonl path:
- daemon log tail:

### Environment (optional)
- Framework version:
- Operating system:
- harness / model channel:
````

Before submitting, check once more: links and log snippets are masked; do not upload large files in full, just give the relative path and the relevant tail. Documentation that is wrong or missing is also an issue; just write the document path, the section title, and where you think it is inconsistent.

## Related documents

- [Troubleshooting](../runbooks/12-faq.md) — the go-to handbook of symptom → root cause → disposition
- [Logging](../reference/11-logs.md) — log locations, formats, line types, and troubleshooting entry points
- [Lifecycle and state machine](../getting-started/03-lifecycle.md) — reading STATE states and freeze/recovery
- [Files and data map](../reference/10-artifacts.md) — the map for locating every artifact and file
- [Dashboard handbook](../guides/08-dashboard.md) — the self-diagnosis entry points in the UI
- [Security and privacy](../guides/17-safety-privacy.md) — the masking boundary before you submit materials
