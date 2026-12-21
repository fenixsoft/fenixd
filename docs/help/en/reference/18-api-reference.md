# API reference

> Last updated: 2026-12-21 ｜ Applies to: ≥ v0.2.31

This chapter is the complete HTTP API list of the Dashboard web service (127.0.0.1:8787), giving the path, method, key parameters, and response codes of every endpoint and explaining its boundary with the command-line channel; the list corresponds one to one to the actual registrations of the route mixins under `core/dashboard/routes/`. The CLI chapter covers the `/fenix-*` skills and `bin/` helper scripts, aimed at agent sessions and command-line operation. The two are different channels and have no one-to-one correspondence, except that skills such as `/fenix-approve` trigger actions internally through the API.

## Conventions

- **Authentication**: none. The service binds only to `127.0.0.1` (default port 8787), and the security boundary is the local loopback (see [Security and privacy](../guides/17-safety-privacy.md#runtime-user-and-permission-assumptions)); for remote access you need to build your own tunnel.
- **Responses**: success returns JSON (`Content-Type: application/json`); errors uniformly take the form `{"error": "<generalized message>"}`, and error responses do not leak server file system information. Some list endpoints support ETag negotiation (a matching `If-None-Match` returns 304).
- **Project parameter**: the vast majority of endpoints accept `?project=<name>` (name is the project name registered with the Dashboard); when omitted, some aggregate endpoints aggregate across projects.
- **POST body**: JSON (`Content-Length` limit 256KB); a POST that only reads query parameters may have no body.
- **Single-source statement**: this list is produced by reconciling the route registries (`_API_GET_ROUTES` / `_API_POST_ROUTES` / `_API_DELETE_ROUTES` in `core/dashboard/routes/base.py`) against the mixin implementations; the code is the only source of truth for this chapter, and when the implementation changes the code wins.

## SPECs and projects

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/projects` | — | Project list + each project's aggregate summary; 200 |
| DELETE | `/api/projects/<name>` | — | Remove a monitored project; 200 / 404 |
| POST | `/api/projects/<name>/start` | — | Start the project daemon (suffix route) |
| POST | `/api/projects/<name>/stop` | — | Stop the project daemon |
| POST | `/api/projects/<name>/restart` | — | Restart (goes through the drain window, see [Governance and safeguards](../guides/07-governance-safeguards.md)) |
| POST | `/api/projects/<name>/install-hosting` | — | Install/reinstall the systemd hosting unit |
| POST | `/api/project/describe` | body: project description | Generate the project description with AI |
| GET | `/api/overview` | — | Cross-project status statistics / task progress / issues / active runs; 304 negotiation |
| GET | `/api/specs` | `?project=` | Summary of all SPECs in a project |
| GET | `/api/specs/<spec>` | `?project=` | Full detail of a single SPEC; 404 if it does not exist |
| GET | `/api/spec-doc` | `?project=&spec=&doc=<proposal\|design\|tasks>` | Raw text of a SPEC document; `{found, content}` |
| POST | `/api/spec-error-clear` | `?project=&spec=` | Clear the SPEC error field (written back to STATE.md atomically as empty) |
| POST | `/api/spec-priority` | `?project=&spec=`, body `{"priority": 1-9}` | Set the priority; 400 validation / 404 |
| POST | `/api/spec-delete` | `?project=&spec=` | Soft delete (moved to archive, removed from STATE); 409 while running |
| POST | `/api/spec-archive` | `?project=&spec=` | Archive a terminal-state SPEC; only done/pushed, otherwise 403 |
| POST | `/api/spec-admin-invoke` | `?project=&spec=` | Manually invoke Admin; 409 while one is in progress |
| POST | `/api/spec-freeze` | `?project=&spec=` | Manually freeze a SPEC (status→blocked, error gets the "用户指令冻结：" prefix, and the agent running at freeze time is stopped); 404 if it does not exist |
| POST | `/api/spec-unfreeze` | `?project=&spec=` | Unfreeze: restores the pre-freeze status and clears error; an unfrozen SPEC is an idempotent no-op; 404 if it does not exist |
| POST | `/api/spec-start-after` | `?project=&spec=`, body `{"value": iso\|null}` | Scheduled pickup; 400 if invalid / 403 in a terminal state |
| POST | `/api/spec-freeze-config` | `?project=&spec=`, body `{"mode": permanent\|scheduled\|unfreeze, "until"?: iso}` | Freeze management; 400 if invalid / 409 if not frozen |
| POST | `/api/spec-budget` | `?project=&spec=`, body `{"budget": integer\|null}` | per-spec implementation attempt budget override; 400 if the key is missing/invalid / 403 in a terminal state |
| POST | `/api/spec-activate` | `?project=&spec=` | Manually activate a pending-activation SPEC |
| POST | `/api/spec-resume` | `?project=&spec=` | Manually resume a blocked SPEC |
| POST | `/api/spec-promote` | `?project=&spec=` | Draft promotion (the manual half-step of `gates.promote_mode`) |
| POST | `/api/spec-task-reflow` | `?project=&spec=` | Task reflow |
| POST | `/api/spec-re-review` | `?project=&spec=` | Send back to plan review |
| POST | `/api/spec-approve-push` | `?project=&spec=` | Approve and push a done SPEC (writes a signal; the daemon consumes it and performs the merge and push); 409 if the daemon is not running/a signal already exists, 403 if not done |

## Run records and events

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/runs/<run_id>` | `?project=` | Artifact stream of a single run (jsonl summary); 404 |
| GET | `/api/runs/<run_id>/prompt` | `?project=` | The run's header prompt (prompt-viewer) |
| POST | `/api/runs/<run_id>/watch` | `?project=` | Watch a run (timeline visibility) |
| DELETE | `/api/runs/<run_id>/watch` | `?project=` | Unwatch |
| POST | `/api/run-cancel` | `?project=&run_id=`, optional `reason` | Manually cancel a run (writes a cancel signal file; the daemon picks it up and executes it on its next loop); 400 if run_id is missing / 400 if not running, 409 if an unconsumed request exists or the daemon is unmanaged, 404 if the project does not exist |
| GET | `/api/events` | `?project=&minutes=N` | Structured events of the last N minutes |
| GET | `/api/chain` | `?project=` | Read-only view of the disposition chain (in progress/queue/quota watermark) |
| GET | `/api/admin-activities` | `?project=` | Administrator activity timeline; 304 negotiation |

## Configuration and prompts

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/config` | `?project=` | Read the managed configuration (llm / agents.models / gates.approve_mode); 304 negotiation |
| POST | `/api/config` | `?project=`, body: configuration section | Write back the managed configuration (atomic write); 400 if validation fails |
| POST | `/api/config/sync-from-user` | `?project=` | Sync from the user-level configuration |
| POST | `/api/config/quick-assign` | body: template | Assign models to all agent roles in one click |
| POST | `/api/config/llm-health-check` | body: Provider probe target | Manual Provider health check (read-only probe; always 200 with the business result) |
| GET | `/api/prompts` | `?project=` | Agent prompts (shared layer read-only + project-level additions) |
| POST | `/api/prompts` | `?project=`, body `{"agent_type","content"}` | Save project additional prompts; 400 outside the whitelist, 403 for a self-referencing project |
| GET | `/api/todo` | `?project=` | Read the maintenance work list (todo.md) |
| POST | `/api/todo` | `?project=` | Write back todo entries |
| GET | `/api/hooks/audit` | `?project=` | hook audit records |

## Verification contract and regression

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/verify-yaml` | `?project=` | Raw text of `.fenix/verify.yaml` |
| POST | `/api/verify-yaml` | `?project=`, body: contract YAML | Save by overwriting the whole file; 400 if YAML/structure validation fails |
| GET | `/api/verify-yaml-template` | — | Raw text of the contract template |
| POST | `/api/verify-yaml-autodraft` | `?project=`, body `{"overwrite"?: bool}` | AI-draft the verification contract; returns skipped if the contract is valid and there is no overwrite |
| GET | `/api/regression/result` | `?project=` | Snapshot of the latest full regression result |
| GET | `/api/regression/config` | `?project=` | Read the regression configuration |
| GET | `/api/regression/fix-result` | `?project=` | Regression auto-fix result |
| POST | `/api/regression/run` | `?project=` | Manually trigger a full regression (writes a signal); 409 if one is in flight |
| POST | `/api/regression/run-issues` | `?project=` | Rerun a targeted subset of the failed issues |
| POST | `/api/regression/autodraft` | `?project=` | Have AI fill in the regression section (invokes Admin) |
| POST | `/api/regression/fix` | `?project=` | Trigger auto-fix of regression issues |

## Alerts and operations

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/alerts` | `?project=` | Alert/disposition records (by default an aggregate of unhandled items across projects); 304 negotiation |
| POST | `/api/alerts/<id>/handled` | `?project=` | Mark an alert as handled |
| POST | `/api/alerts/<id>/revert-supersede` | `?project=` | Revert the supersedes relationship |
| POST | `/api/alerts/clear` | — | Mark the unhandled alerts of all projects as handled in one go |
| POST | `/api/alert-resolve` | body: verdict choice | Submit a human verdict on a choice (including the human-only execution exclusion set check) |
| GET | `/api/arbiter/status` | `?project=` | Arbiter autonomous verdict lane status |

## Command center

Cross-project aggregate read-only endpoints (the data source of the Command center page): `?project=` optionally names a single project, and by default the aggregation is cross-project; a missing project returns 200 + an `error` dict (a deliberate contract, same as the alerts endpoint); none of them support ETag negotiation (unconditional 200).

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/command-center/kpi` | `?project=` | Four KPI metrics + gateway configuration state |
| GET | `/api/command-center/pipeline` | `?project=` | Five-column board of SPEC statuses |
| GET | `/api/command-center/ledger` | `?project=` | Ledger of the latest 50 runs across projects |
| GET | `/api/command-center/inbox` | `?project=` | Read-only assembly of the verdict inbox (execution goes through `POST /api/alert-resolve`; this endpoint executes nothing) |
| GET | `/api/command-center/org` | `?project=&window=today\|7d\|all` | Organization grid lane cards + product team summary (an invalid window value defensively falls back to today) |
| GET | `/api/command-center/spec-runs` | `?project=&spec=&window=` | Per-SPEC round aggregation; project and spec are **both required**, and a missing one returns 200 + an error body with no fallback to cross-project aggregation |

## Code review and defect fixing

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/code-review/items` | `?project=` | Review findings ledger |
| GET | `/api/code-review/progress` | `?project=` | Review progress |
| GET | `/api/code-review/fix-progress` | `?project=` | Fix progress |
| GET | `/api/code-review/fix-run-result` | `?project=` | Fix batch run result |
| GET | `/api/code-review/run-result` | `?project=` | Review run result |
| POST | `/api/code-review/run` | `?project=` | Manually trigger a periodic review |
| POST | `/api/code-review/fix-run` | `?project=` | Manually trigger auto-fix |
| POST | `/api/code-review/generate-spec` | `?project=` | Turn a finding into a fix SPEC |
| POST | `/api/code-review/items/status` | `?project=`, body: entry status | Update the dispatch status of a ledger entry |
| GET | `/api/quality/ocr-status` | `?project=` | open-code-review installation status |
| POST | `/api/quality/ocr-install` | `?project=` | Install open-code-review in one click (synchronous npm install) |

## Self-evolution and knowledge

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/evolution/items` | `?project=` | Self-evolution entry list |
| GET | `/api/evolution/analysis` | `?project=` | Analysis progress |
| GET | `/api/evolution/draft` | `?project=` | Draft content preview |
| GET | `/api/evolution/accept-status` | `?project=` | Acceptance status |
| POST | `/api/evolution/accept` | body: entry id | Accept an entry (the draft is handed to the SPEC pipeline) |
| POST | `/api/evolution/reject` | body: entry id | Reject an entry |
| POST | `/api/evolution/delete` | body: entry id | Delete an entry |
| POST | `/api/evolution/clear-todo` | body | Clear the todo |
| GET | `/api/knowledge/index` | `?project=` | Knowledge source of truth index |
| GET | `/api/knowledge/file` | `?project=&path=` | Raw text of a knowledge page |

## Architecture view and project files

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/architecture/status` | `?project=` | Architecture diagram generation status |
| GET | `/api/architecture/diagram` | `?project=` | Architecture diagram data |
| POST | `/api/architecture/refresh` | `?project=` | Trigger generation in a background thread |
| GET | `/api/project-files/list` | `?project=&path=` | Project file tree listing |
| GET | `/api/project-files/content` | `?project=&path=` | File content |
| GET | `/api/project-files/raw` | `?project=&path=` | Raw file bytes |
| GET | `/api/project-files/download` | `?project=&path=` | File download |

## Auto-update

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/update/status` | — | Framework/plugin versions and update status (`~/.fenix/update/status.json`) |
| POST | `/api/update/check` | — | Check for updates synchronously |
| POST | `/api/update/apply` | — | One-click update (detached orchestration that returns on acceptance); 409 if a run is in flight / an update is in progress |
| GET/POST | `/api/update/mirror` | body `{"mirror": ...}` | Choose the download source; the GET response carries the current `proxy` value and `enabled`; 400 for an invalid value |
| POST | `/api/update/proxy` | body `{"proxy": ...}` | Save/clear the update egress proxy (empty string = clear); 400 + `invalid-proxy` for a non-string or invalid format; 400 + `config-invalid` when the configuration file is in a bad state |
| POST | `/api/update/proxy-check` | body `{"proxy": ...}` | Probe github.com and api.github.com reachability through the proxy (reads and writes no configuration); a failed probe is a business result, always 200 + `{ok, latency_ms, error}`; 400 + `invalid-proxy` without probing for an invalid format |
| POST | `/api/update/desktop-rebind` | — | Bind the desktop profile to the new plugin root in one click |
| POST | `/api/update/auto-check` | body | Automatic check switch |
| POST | `/api/update/dismiss` | body | Dismiss the update prompt |

## Help center

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/help/docs` | — | Document list `[{name, title, group}]` (README on top, ordered by reading flow) |
| GET | `/api/help/doc` | `?name=<relative path>` | Raw Markdown of a single document; 400 for a whitelist/path-traversal violation, 404 if it does not exist, 500 if the read fails |
| GET | `/api/help/image` | `?name=<relative path>` | Local image bytes (extension whitelist + MIME mapping + path-traversal protection); 400/404/500 as above |
| POST | `/api/help/feedback` | body `{"doc", "verdict", "comment"?}` | Persist document feedback (appended to `.fenix/help_feedback.jsonl`); 400 if doc is not in the list/verdict is invalid/comment is too long, 500 if the write fails |

## Test workstations

Read-only probe surface (optional fenixd-playgroup deployment; when not installed it always returns 200 + an empty `installed:false` payload, never 5xx). For semantics see [Test workstations](../guides/21-playgroup-workstation.md).

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/playgroup/summary` | — | Probe summary (two-sided probe + 60s TTL cache): `installed` + the whitelist of public endpoint fields (no SSH/credential surface) |
| GET | `/api/playgroup/logs/<endpoint>` | Endpoint name as a path parameter | Tail read of the JSONL operation log (the last 50 entries, newest first); 400 for an endpoint name outside the whitelist, 200 with an empty payload if the file is missing |
| GET | `/api/playgroup/viewer/<endpoint>/<path>` | Endpoint name as a path parameter + suffix path | Same-origin reverse proxy for the noVNC viewer (HTTP GET forwarding + raw WebSocket tunnel); only forwards addresses registered in the registry (SSRF protection), 404 if unregistered, 404 if the upstream is unreachable (never 5xx) |

## Integration verification

Integration verification lane endpoints: the read side of the round ledger plus trigger/stop signals.
Both trigger and stop use the "write a file signal, the daemon lane consumes and executes it" pattern (isomorphic to run-cancel);
the workstation probe semantics are the same as the [Test workstations](../guides/21-playgroup-workstation.md)
(registry + describe two sides, "not installed" semantics when not installed, never 5xx). For round semantics see
[Verification system](../guides/05-verification.md).

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/api/integration-verify/specs/<spec>/rounds` | query `project` | Round list (merged view of the ledger + the live verdict stream) + the `installed` workstation probe flag; always 200 with an empty list when not installed, not an error |
| POST | `/api/integration-verify/specs/<spec>/trigger` | query `project`, optional `flavor` (`windows` / `windows-ssh` / `linux-ssh` / `android`) | Start a new round: a done/pushed SPEC appends a round (not a gate round), an integrating SPEC is a user resend (a gate round); 403 in any other status; workstation not installed **200 + `{ok:false, installed:false}`** (not 5xx); invalid `flavor` **400**; flavor not ready **200 + `{ok:false, flavor_unavailable:true, flavor:<flavor>}`** and no signal is written; the default `flavor` is taken from the configuration `iv.flavor` (which in turn defaults to `windows`); 409 if the daemon is unmanaged; 409 if an unconsumed signal already exists; acceptance 200 + `{ok:true, requested:true, flavor:<flavor>}`, and the signal file carries `flavor` |
| POST | `/api/integration-verify/specs/<spec>/rounds/<n>/stop` | query `project`, round number in the path | Stop the active round (interrupt the agent session + destroy the container); 404 if the round does not exist, 200 + `{ok:false}` if already terminal (idempotent refusal), 409 on a single-slot signal conflict, acceptance 200 + `{ok:true}` |

## Prototype and UI debug annotations

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| POST | `/api/proto/<project>/<spec>/feedback` | body: annotation data | Persist prototype annotations (the fenix-prototype channel, see [UI annotation](../guides/16-prototype-annotation.md)) |
| GET | `/api/proto/<project>/<spec>/feedback` | — | Read the annotation list |
| DELETE | `/api/proto/<project>/<spec>/feedback` | — | Clear annotations |
| POST | `/api/uidebug/<host>/<path>/feedback` | body: annotation data | Persist UI debug annotations (the fenix-ui-debug channel) |
| GET | `/api/uidebug/<host>/<path>/feedback` | — | Read the annotation list |
| DELETE | `/api/uidebug/<host>/<path>/feedback` | — | Clear annotations |

## Other

| Method | Path | Parameters | Description and key response codes |
| --- | --- | --- | --- |
| GET | `/` | — | v3 dashboard home page (static assets served under the `/` prefix) |
| GET | `/api/stream` (SSE) | — | Persistent SSE long connection of structured events (the first hello frame carries a cid for the frontend to subscribe to run deltas); 503 when the connection count reaches the limit, and the client should degrade to polling `/api/events` |
| GET | `/screenshots/<project>/<spec>/<file>` | — | Verification screenshots (path-traversal protected, registered projects only) |

## Related documents

- [CLI guide](04-cli.md) — The `/fenix-*` skills and `bin/` helper scripts (the command-line channel)
- [Dashboard handbook](../guides/08-dashboard.md) — How each page consumes these endpoints
- [Security and privacy](../guides/17-safety-privacy.md) — The service binding and the boundary of the no-authentication model
