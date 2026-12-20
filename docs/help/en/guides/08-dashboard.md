# Dashboard handbook

> Last updated: 2026-12-20 ｜ Applies to: ≥ v0.2.31

This page walks through the Dashboard's features and entry points page by page and facet by facet, covering integration verification, quality gates, and every tab of the settings page, and it points out where alert disposition happens.

The Fenix Web Dashboard lives at `http://localhost:8787`. It is the cross-project hub for visual monitoring and operations, where you can check progress, handle alerts, or adjust configuration from day to day.

## Launching

```text
/fenix-dashboard
```

The command prints an access URL you can paste straight into your browser. The Dashboard process is a standalone long-running service that `/fenix-dashboard` starts or reuses; when the target port is already taken, the existing dashboard instance takes over automatically, so two instances never fight over the port.

## Sidebar menu

| Menu | Path | Purpose |
|------|------|------|
| Overview | `/overview` | Cross-project status counts, task progress, problems, active runs |
| Projects | `/projects` | The project list and a summary for each project |
| Config | `/settings` | Configuration management, the verification contract, the token budget panel (the menu is named Config, but the route is still /settings) |
| Ops | `/activities` | The Administrator activity timeline + manual alert disposition |
| Command Center | `/command-center` | Cross-project execution overview with three views, the org grid / pipeline board / execution ledger, polling silently every 60s |
| Help | `/help` | The help documentation center (this doc set) |

![Command Center: a cross-project execution grid organized by lane](../../images/08-command-center.png)

## Page-by-page walkthrough

### Overview page (/overview)

The Overview page is the one you open most often, and it answers "how are things overall right now". It aggregates the cross-project SPEC total with counts by state, task completion based on task_done/task_total, blocked and alert counts per project, and the list of in-progress Agent runs grouped by type.

![The Overview page: four metric cards and the cross-project ledger](../../images/08-overview-full.png)

#### Workstation observation

The Overview page focuses on cross-project status and does not show a persistent workstation panel, that is, the playgroup panel. The typical case for watching a workstation is following one SPEC's integration verification, so the entry points live in the integration verification timeline node and round dialog on the SPEC detail page (see "SPEC detail page" below), and the read-only `/api/playgroup/*` endpoints remain. For the command surface and live view of each flavor, probe semantics, how agents consume workstations, and symlink registration, see [Test workstations](21-playgroup-workstation.md).

### Projects page (/projects)

The Projects page lists every registered project. Each card shows the daemon health, the SPEC count and state distribution, task progress, the verification scenario count, and the project description. Project-level actions also live here: start/stop to start or stop the daemon, install-hosting to install hosting, delete for a soft delete, and regenerate description.

![The Feature dev facet of the Projects page: the SPEC ledger with state and mode columns, task progress, and verification counts](../../images/01-ledger-done.png)

#### Project description (bilingual)

The project description is stored under two keys, `project.description` and `project.description_en`, in the project's `.fenix/config.yaml`, the first in Chinese and the second in English, and it **switches automatically with the interface language**: the Chinese UI shows the Chinese description and the English UI shows the English one; when the selected language's description is empty it falls back to the other language, and only when both are empty does it show "No description". Keyword search in the Overview page ledger matches both descriptions. You maintain the description under the Project tab of the settings page after selecting a specific project; that tab is internally named project-profile and has separate Chinese description and English description editing areas, and one save writes both keys. AI auto-generate produces both languages at once and overwrites both keys; when only Chinese has a value and English is left empty, the English UI falls back to Chinese. fenix-setup generates the bilingual description automatically at initialization.

#### SPEC titles follow the interface language

Each SPEC stores its title bilingually in its `.spec.yaml` under two keys: `title` (the display title in the project locale language, see the [configuration reference](../reference/09-config.md#general)) and `title_en` (the English title, optional). The list and detail endpoints return both keys as is and **pick which one to show by the current interface language**: the Chinese UI prefers the Chinese title and the English UI prefers the English one; when the current language's title is missing it falls back to the other language's title; when both are missing no subtitle row is rendered (the main row shows the SPEC's English name, as before). Selection and fallback take effect on the consuming side, so switching the interface language needs no refresh or refetch. Name search in the Feature dev facet of the project detail page matches both titles, so under the English UI a Chinese title keyword still finds the same SPEC. Title language is decoupled from agent output language (`general.locale`): the interface language follows the host, while the output language follows the project configuration.

#### Agent output language per SPEC (the locale field)

The optional `locale` field in `.spec.yaml` (values `zh` / `en`) decides the agent output language of **that SPEC itself**, with the precedence SPEC `locale` → project `general.locale` → `zh`: once a SPEC drafted in English sets `locale: en`, everything its later runs (implementation, review, verification, fix) produce, including documents, summaries, and reasoning, is in English even when the project as a whole is Chinese. The field is written by /fenix-new at intake (it defaults to the project locale; when you draft in another language the matching value is written, and `--modify --locale` can change it), and a SPEC created by evolution writes the project locale at the time it lands on disk. When the field is missing or invalid it falls back to the project `general.locale`, and existing SPECs behave as before. Note that the field only affects content produced afterwards; historical run records (Chinese summaries, reasoning, and so on already produced) are historical facts and do not change with the field, and the Dashboard UI does not display it.

#### Hosting badges and "Install hosting"

The daemon status badge on each card renders in three hosting states, driven by the `daemon` + `hosting` fields returned by `/api/projects` and `/api/overview`:

| Shown | Hosting state | Meaning |
|------|---------------|------|
| `Running` | `managed` | The daemon is managed by the supervisor, so file signals such as restart_request / approve-and-push have a consumer |
| `Running · unmanaged` | `unmanaged` | A bare daemon: the process is running but there is no supervisor, so nobody consumes file signals (the typical state of existing projects) |
| `Not running` | `stopped` | The daemon is not running |

The action menu of an `unmanaged` project gains an "Install hosting" item that runs stop the bare daemon → start through the supervisor in one click and moves it to `managed`; for an already managed project it returns idempotently without restarting. "Restart" and "Approve push" on an `unmanaged` project are rejected with a prompt to install hosting first: before a file signal is written there must be a consumer, which keeps a signal from lingering forever and locking up every later approve-and-push on that project.

#### Project detail facets (/projects/:name)

Click a project card to open the detail page, whose top Tabs are Project home, Feature dev, Code review, Test regression, Architecture blueprint, and Project knowledge. Project home is the entry to file browsing and the README (see the next section); Feature dev is the default facet and hosts the SPEC list and state actions; Code review hosts the code-review issue ledger and actions such as manual triggers (see below). Each facet is gated on active, fetching data only when selected, so unselected facets make zero requests.

#### Project home facet (read-only file browsing)

The Project home facet is a GitHub-style read-only file browser for the project and offers no write operations. When you enter the detail page directly, Feature dev is still selected by default; the facet loads only when you click the Project home tab, and the URL carries `?tab=home`. From top to bottom the page has the latest-commit bar for the root directory, breadcrumbs, the file table, and the README box. The latest-commit bar shows the author, short hash, and relative time; its right end shows the current branch name as a single read-only value with no switching, and it is not rendered while a file is open. Breadcrumbs appear once you enter a directory, with the project name as the root node, and you can step back level by level.

The file table has four columns: name, size, latest commit message, and latest commit time. The size column shows the actual size for files, scaled automatically across B/KB/MB/GB, and shows Directory for folders; the latest commit time column shows "—" for entries with no commit history. The table sorts directories first and names case-insensitively in ascending order; on narrow screens, meaning widths below 768px, only the name column remains. Row icons share a blue palette: common extensions such as ts/js/py/vue/rs/go/css/json/yaml/sh/Dockerfile/.gitignore show their brand icons, md/pdf/zip/images/audio/video and the like show the matching type icon, and everything else gets the generic file icon. Click a directory row to enter the subdirectory; click a file row to open the file content box. The three cards, file list, file content, and README, all use a bento tile style with hairline borders, 12px corners, and a white background with a soft shadow, consistent with the cards on other tabs. The content box header holds the icon, file name, type badge, line count and byte count, and a download button, and the body renders by file type. `*.md` files render as full GFM through the same safe pipeline as the README; image files such as png/jpg/jpeg/gif/webp/bmp/ico/avif/svg show the original directly, with no text channel and no truncation, and a degraded notice appears if loading fails; common code types such as Python/TS/JS/Go/Rust/C family/YAML/TOML/JSON/Shell and build files such as Makefile/Dockerfile are shown with syntax highlighting and line numbers in the oneLight theme; other files stay as monospace plain text. When text content exceeds 256 KB only the first 256 KB is rendered, with the notice "File too large; showing the first 256 KB only; download to view the full content"; binary files other than images are not previewed and only the download remains. When a directory has more than 200 entries, a truncation bar appears under the table. If `README.md` / `readme.md` exists in the root directory, a README box renders below the table as GFM; it hides while a file is open and returns when you go back to the directory.

URL persistence is carried by `?tab=home&path=<path>`, which records the current browsing location, so refreshing the page, sharing the link, or using the browser's back and forward buttons lands on the same directory or file; back in the root directory the `path` parameter is removed, and when you switch to another facet neither parameter appears. Projects that are not git repositories or have no commit history yet show the empty state "Not a git repository, or no commit history yet" instead of an error dialog. The backend channels are `GET /api/project-files/list|content|download|raw`, where raw is the inline image display channel; it lists git-visible files along with gitignored entries, and ignored directories and files such as node_modules, dist, and .history **are shown in grey alongside the rest** and can be clicked into, an ignored entry with the same name as a visible one is not greyed, and `.git` never appears; untracked files are listed too. The size column is left-aligned.

The Feature dev facet's filters cover tab / search term / multi-select state / type / archived filter, and these conditions are written into the URL and stay sticky; they survive a refresh, a shared link, or the browser's back and forward navigation. Parsing uses a whitelist plus fail-safe, so invalid parameters are ignored silently and never affect list rendering.

The Test regression facet reads the latest full regression snapshot, `.fenix/regression/last-run.json`, through `GET /api/regression/result` and renders by snapshot state:

| Snapshot state | What is shown |
|------|------|
| All green, i.e. passed | The overview card shows the test command `cmd`, total cases, passed count, execution time (local time zone), and total duration; if there are long-running cases, meaning a single case took longer than `regression.long_test_threshold_seconds` in `verify.yaml`, default 8s, a long-running case table is still shown beneath it |
| Failures / errors / timeouts / long-running cases present | A results table renders beneath the overview, listing each abnormal case's name, file:line, duration, and category (failure / error / timeout / long-running), with the abort reason attached for timed-out cases |
| Never run, i.e. never_run, or the result is unparseable, i.e. parse_error | Shows the guidance state "No full regression has been run yet" or "result unparseable + reason", with no error and no empty table |

The facet does not host the periodic switch; that belongs to the Quality tab of the settings page. The facet provides a "Run full regression now" button; clicking it writes the `.fenix/regression_request.json` signal through `POST /api/regression/run`, which the daemon main loop consumes, so the regression never runs synchronously inside the HTTP thread, and a regression may run for 1800s. The running state is decided by the `running` field of the server-side snapshot combined with marker freshness, and it survives refreshes.

When the result contains failure, error, or timeout entries, the facet provides an "Auto-fix regressions" button. Clicking it writes the `.fenix/code_fix_request.json` signal, which the daemon consumes; the button enters accepted → executing → done backlink polling at roughly 1-second intervals. Fix progress is shown by the code fix progress card, which reads `.fenix/code-review/fix-progress.json` and the fix-deferred ledger state; the card is **item-level**, with done/total visible item by item, and it also folds in the startup phases of the code-fix run, such as the batch selection and WIP precheck stages. Failed, errored, timed-out, and long-running cases enter the code-fix ledger with the `regression-` prefix; timeout entries are anchored to the regression configuration in `verify.yaml`, and a recurring fingerprint reopens the entry automatically.

The Code review facet is where the code-review issue ledger is displayed and operated, offering Full-repo review, Current-window review, Auto-fix, Generate fix SPEC, and Ignore all; Generate fix SPEC comes with a three-option confirmation dialog. Manual triggers are accepted asynchronously through a backlink: once the request is accepted it reports one of three states, `started` / `dropped` / `failed`, meaning accepted and running, dropped as a duplicate or outside the window, or failed to accept. A repeated trigger inside the acceptance window returns 409 `code_review_ack_pending`, meaning the previous round is still inside the window with no new run; the frontend disables the button accordingly and polls in two stages, and the acceptance receipt lands in `.fenix/code-review/code_review_request_result.json`. Ledger entries can be pinned as false-positive verdicts with a `[fenix-ignore:<item_id>] <reason>` comment, which the review LLM must not report again on re-review; Ignore all sets entries to the terminal ignored state in bulk, and code-fix applies the ignore handling only to exemptable rejection reasons, namely false_positive and not_worth_fixing. Some entries in the issue table carry a "Recurred from" tag next to the title, meaning an earlier entry at the same location already reached the resolved or ignored terminal state and the reviewer has reported a similarly-worded finding there again; the framework records it as a new entry so it returns to the fix pool, and hovering the tag shows the full id of the original entry, which helps confirm whether the earlier fix introduced a regression. The facet also shows a secondary "Last ingest" line reporting the most recent round's ledger ingest as "added N / merged as similar M / dropped by admission K (policy P)": added counts new entries, merged-as-similar counts findings folded into existing entries as wording drift, and dropped counts judgement-class findings blocked by the ledger admission gate; the line is hidden when no ingest record exists. A persistently high drop count means the reviewer's reporting criteria have drifted; see [Governance and safeguards](07-governance-safeguards.md).

The Architecture blueprint facet hosts the project architecture diagram, generated on demand. The system **never generates it automatically**: before the first generation it shows empty-state copy and a "Refresh Architecture Diagram" button, and clicking it makes the backend do no more than accept the request through `POST /api/architecture/refresh`, after which a background thread spawns a one-off headless agent to run the **single-stage** generation pipeline. The agent resolves to claude or dsh per the `agent.harness` setting, and a switch takes effect on the next refresh with no restart; the floorplan skill ships with the repository under `vendor/floorplan/`, needs no installation, and has zero network dependency. The pipeline runs the floorplan script to scan the project code mechanically → divides the system into subsystems per the contract and writes `architecture.json` → iterates build validation until it passes → exports a **self-contained single-file** interactive HTML architecture diagram that inlines all scripts and styles and makes no external requests. Artifacts are stored per project under `.fenix/architecture/`, a gitignored runtime product; floorplan's intermediate products live in `.fenix/architecture/floorplan/`. The diagram is served through `GET /api/architecture/diagram`, and the frontend renders it in an iframe sandbox with `sandbox="allow-scripts"` and no allow-same-origin, so the artifact's scripts are isolated from the main site. During generation the button is greyed out and polls status every 3 seconds through `GET /api/architecture/status`; only one generation may be in flight per project at a time, and a repeated trigger returns 409. The diagram's shape contract requires 3–9 top-level subsystems, large nodes may carry child nodes, calls and data flows must be present, external dependencies are expressed as external nodes, and nodes and descriptions are labeled in Chinese. The artifact is judged mechanically by exit code → file exists and is non-empty → self-contained HTML signature → top-level node count ∈ [3, 9], never by the agent's own account; when the node count cannot be extracted it is recorded as empty and let through, with usability first. A refresh overwrites the old diagram and only the latest one is kept.

When generation fails, troubleshoot it like this. The floorplan skill ships with the repository under `vendor/floorplan/`, with provenance in `VENDORED.md`; it needs no installation and generation has zero network dependency. Package integrity is verified before generation, meaning the key manifest and build script must exist and be non-empty; if you see a failed error saying the package is missing parts due to a broken deployment, the deployment directory is incomplete or damaged, and restoring the package per `vendor/floorplan/VENDORED.md` and clicking "Refresh Architecture Diagram" again is all it takes. Generation uses a **single-stage hard timeout**: the whole generation run may not exceed 1800 seconds, and on timeout the claude process and the process group holding its child processes are killed and the run is judged failed. **A daemon restart interrupts an in-flight generation**; the tab synthesizes the leftover generating state into a failure and notes in the error that generation was interrupted, so there is no need to clean up files, just click "Refresh Architecture Diagram" again.

### SPEC detail page (/projects/:name/:spec)

The upper half of the detail page is SPEC metadata: state, priority, creation and update times, branch, and error. Beneath the metadata are the **page-level tabs**: Run timeline shows the run and event stream, Scenario results shows each verification scenario's result, and the rest are Bug list, Test screenshots, and Hook. The right side of the header holds the integration verification entry. A SPEC whose `.spec.yaml` declares `integration_verify: true` shows a purple "Integration Verify (declared)" badge; a done/pushed SPEC or one in integration verification shows a "Start Integration Verify" button, and clicking it opens a confirmation layer explaining that a new round is appended on a fresh container workstation / the existing done conclusion is unaffected / the container is destroyed after use. When playgroup is not installed, clicking shows a not-installed notice, starts no round, and produces no 5xx. When playgroup reports several workstation flavors such as `windows_ssh` / `linux_ssh` / `android`, the confirmation layer shows a "Workstation flavor" dropdown with the options Windows Desktop / Windows SSH / Linux SSH / Android, defaulting to the `iv.flavor` setting; if the configured value is not an available flavor it falls back to Windows Desktop, and the selection is submitted with the trigger request. When only the Windows flavor is available the selector is not rendered, and the UI and the request behave as before. When the server returns "Workstation flavor not ready", the frontend shows the notice and starts no round.

![The Run timeline tab on the SPEC detail page: state transitions, Agent run nodes, and verification results](../../images/01-spec-timeline.png)

![The Scenario results tab on the SPEC detail page](../../images/01-spec-scenarios.png)

#### Integration verification nodes and the round dialog on the run timeline

Once a SPEC declares integration verification or the user triggers it manually, the run timeline renders a separate node for **every integration verification round**. A node shows the round number, a status Tag of Running / Passed / Failed / Stopped / Queued, and a meta row made up of the container endpoint, workstation flavor, elapsed time, and trigger source, where the flavor is one of Windows Desktop / Windows SSH / Linux SSH / Android. An active round node carries a scenario progress bar showing scenario progress N/M plus a live-view hint: "click the node to view the live screen" for the Desktop and Android flavors, "click the node to view the live terminal" for the Windows SSH / Linux SSH terminal flavors, never VNC-specific wording. A failed node is a red tile annotated "failed at scenario N"; the nodes of several rounds on the same SPEC sit side by side in time order.

Click a node to open the **integration verification round dialog**, structured as follows.

| Block | Content |
|------|------|
| meta bar | Trigger source (declared at intake / done append / user re-trigger), container endpoint (marked "endpoint mapping" when the CLI does not support custom ids), workstation flavor, execution lane (the Agent lane), scenario source, and elapsed time |
| Live view entry card | Collapsed by default, with no large picture embedded. An active round shows a live status dot + endpoint + a "pop out live view" button; clicking it opens the live page in a separate window through the same-origin reverse proxy `/api/playgroup/viewer/<endpoint>/`. The window is opened by the user's click gesture, and if the browser blocks it the entry card prompts you to allow it. The live type is decided by the endpoint's `viewer_kind`: a noVNC desktop live view for the Desktop flavor, an Android screen for the Android flavor, and a read-only terminal live view for the Windows SSH / Linux SSH flavors, where the observer's keyboard and mouse never reach the workstation and terminal frames render by container width and a fallback ratio rather than the remote resolution; when the endpoint has no registered viewer, no live entry is offered. For a failed/stopped round the entry card presents frozen · container destroyed semantics, and clicking it opens the operation log replay for that endpoint; the container is destroyed after use, and the last frame and operation record are preserved as evidence in the JSONL trace |
| Integration scenario list | Left column. The Agent lane executes the scenarios one by one; each carries a timestamp and a Passed / Running / Pending / Failed status Tag, and a failed scenario has its failure reason attached |
| Operation log | Right column. Tail-read from the playgroup JSONL, shown in monospace in time order; bad lines are skipped and counted in a notice |
| Footer actions | An active round offers "Stop verification" and "View full JSONL log"; stopping requires confirmation, after which the round is marked stopped, the agent session is interrupted, and the container is destroyed. Stopping is not a failure verdict, and a SPEC declared at intake stays in integration verification. A failed/stopped round offers "Re-trigger integration verify"; when a SPEC declared at intake is in the integration verification stage, the re-triggered round is a gate round, and done is released only when it passes. When several flavors are available, re-triggering also selects a "Workstation flavor" first, sharing the options and default derivation with the detail page header, and the selection is submitted with the re-trigger request |

The dialog of an active round polls every 3 seconds to refresh the scenario list and log, with no full-page refresh. The full round lifecycle data can also be queried through `GET /api/integration-verify/specs/<spec>/rounds`; see the [API reference](../reference/18-api-reference.md).

A SPEC's design documents are not in the page-level tabs; you view them through the **document dialog**. The dialog's tabs are, in order, the Proposal, the Design, and the Tasks, followed by the Test Scenarios list and the Verification Report. Page-level tabs and dialog tabs belong to different levels, so do not confuse them: "the Hook tab comes after Test screenshots" describes the page-level tab order, while the Proposal, Design, and other document tabs belong to the dialog.

The detail row toolbar concentrates the operations you can run on a single SPEC:

| Action | What it does |
|------|------|
| Adjust priority | Values 1-9, P1 is the highest |
| Freeze / Unfreeze | Freezes manually into blocked with a marker; unfreezing restores it |
| Clear error | Clears the error field in place and writes it back to STATE.md |
| Resume | One-click recovery for a SPEC held in the cancelled-hold state: it first decides whether the implementation branch can be kept; on a hit it keeps the branch to continue the work, zeroes the related counters, and wakes dispatch immediately, and on a miss it degrades to an ordinary re-dispatch. Terminal, frozen, or non-hold states are rejected idempotently |
| Archive | Moves a terminal-state SPEC directory into archive |
| Delete | Soft delete: removes the STATE.md entry and moves the directory into archive |
| Call in Admin | Manually invokes the Administrator by writing admin_invoke_request.json |

**Freeze** immediately terminates every agent running under that SPEC, including review, implementation, verification, and fix roles, and the scene is preserved through a WIP checkpoint; after unfreezing, if the kept branch has unmerged commits, the work resumes automatically on that branch with no need to start over. **Delete** first stops every agent running under that SPEC and waits for terminal states; only once all are terminal is the directory moved into the archive. When agents are running, deletion is accepted asynchronously: the API returns `stopping: N`, the frontend shows "Accepted; stopping N running agent(s)", and the spec row disappears once it finishes; when the daemon is unmanaged the request is rejected with 409.

The detail page also has a Hook tab, a page-level tab placed after Test screenshots. Its blocks are as follows; for the full semantics of events and actions see the [configuration reference](../reference/09-config.md#hooks).

| Block | Content |
|------|------|
| "Active Hooks" | Shows global hooks merged with this SPEC's spec-level hooks, with the source column marked global / this spec, including on/off state |
| "Hooks for this spec" | Add, remove, edit, enable, and disable subscriptions exclusive to this SPEC; the form is a subscribed-events multi-select + an action dropdown + parameters shown or hidden by action type, where the parameters include the Webhook URL, Shell command, commit message template, timeout seconds, and the legacy target key |
| "Recent runs" | Shows the tail of this SPEC's hook audit, with time, action, result, duration, and summary, and failed runs expose the error details |

### The Quality gates card

In the wrap-up phase after implementation, the SPEC detail page shows a Quality gates card that lists the gates of the wrap-up chain in a fixed order: **full-suite**, the full test suite → **frontend-build**, the frontend build → **code-review**, the code quality review → **interaction-contract**, the interaction contract → **result-artifact-gate**, the hard result artifact gate → **deliverable-guard**, the deliverable guard.

Each gate's state is one of passed / failed / running / skipped / pending / unknown, and the "done" decision = passed + skipped. Three of them are persisted from `.fenix/verify-progress/<spec>/quality-gates.json` in the shape of a nested `{"gates": ...}` object; the other three are synthesized by the framework. Invalid JSON or unrecognized keys raise a reconciliation alert, and the display falls back to placeholder copy rather than going blank.

**Terminal-state exemption**: once a SPEC reaches a terminal state, full-suite shows skipped, because the verification chain has already closed out and no make-up run is required; the interaction contract gate is exempt when its comparison baseline equals the current commit, that is, merge_base == head_commit.

**List page linkage**: the SPEC row on the Projects page shows an orange Gates stage during certain windows, meaning implementing with every task checked off but not yet settled, or testing with the interaction contract review running. To find out which gate a SPEC is stuck at, look at the gates on the detail page card whose state is not passed/skipped, then cross-check the verification report and run records.

**Readable run records**: the Run timeline tab denoises and aggregates the event stream. Heartbeat events are silent and hidden; informational events render as semantic system bars, a provider switch shows "model route <model> @ <provider> (leg i/n)", and a transient-failure retry shows a backoff notice; tool calls of the same kind are aggregated into one group; thinking blocks are collapsed by default and can be toggled in the output panel; when there are too many events, "load earlier events" pages backwards instead of rendering everything at once.

### Settings page (/settings)

The settings page handles configuration management, and its tabs are divided by scope into user-level and project-level. The **user level** has 12 tabs, and after you select a specific project 3 project-level tabs are **appended**, listed below.

![The Models tab of the settings page: Providers and model assignment](../../images/08-settings-llm.png)

![The Prompts tab of the settings page: prompt bodies rendered as Markdown](../../images/08-settings-prompts.png)

![The Approval tab of the settings page: switches for the three gates of push approval, draft promotion, and plan review](../../images/08-settings-approval.png)

| User-level tab | Internal key | Notes |
|------|------|------|
| Models | llm | |
| Model Assignment | agents | |
| Prompts | prompts | |
| Parallel | parallel | |
| Budget | token | |
| Verify | verify | |
| Quality | quality | |
| Approval | approval | |
| Archive | misc | Archive management and the "source of truth" card |
| System | system | |
| Self-Evolution | self-evolution | |
| Arbiter | arbiter | Disposition chain configuration is folded into this tab and stacked |

| Project-level tab | Internal key |
|------|------|
| Self-Review | self-review |
| Project | project-profile |
| Hook | hook |

The settings page's main capabilities are: reading and writing the managed configuration keys llm / agents.models / gates.approve_mode per project; viewing and editing the verify.yaml verification contract; maintaining the bilingual project description under the Project tab, shown by interface language, see [Project description (bilingual)](#project-description-bilingual); viewing and adjusting the token budget and consumption; managing prompts, meaning viewing the general-layer agents/ prompts and editing project-level additional prompts. The Hook panel manages the current project's global hooks, which apply to every SPEC, uses the same form structure as the Hook tab on the SPEC detail page, and shows recent runs across SPECs.

The Quality tab's internal key is `quality`; it sits after Verify and hosts the code quality gate plus the periodic review and regression settings. The top of the tab shows an ocr environment probe notice, and beneath it are **two cards**, with the section titles Code quality and Regression testing placed outside the cards. The first, the Code quality card, has a single switch, wrap-up code quality review, mapped to `verify.impl_code_review`. When on, the framework starts the wrap-up code review as an **asynchronous parallel lane** at the very moment the implementation merge-back succeeds and the tester is dispatched: the review runs in flight alongside the verification lane, takes no agent turns, and the implementer does not wait; the verdict is joined at the testing exit when the tester concludes verified. When ocr is not installed in the environment it degrades to unavailable and skips automatically, and this switch appears only on the Quality tab. The switch periodic code review maps to `admin.code_review.enabled` and is **folded into the same card**; the Code review facet on the project page keeps only the result display and the manual trigger. When on, a code-review agent is dispatched on the same cycle as the daily self-review to review product code quality, and findings enter the ledger for the Code review facet to consume. Below the switch is the Ledger admission dropdown mapped to `admin.code_review.ledger_admission`, defaulting to "Defects only (defect)", which means the ledger holds only a bounded defect set (major and above, or correctness / security minors); "Everything (all)" restores the legacy admit-everything behavior as a rollback channel; the two settings divide labor with the fix-cadence gate (severity-based deferral) and do not interact, see [Governance and safeguards](07-governance-safeguards.md). Beneath the ledger admission (after the review-scope selection) is the Full-repo fallback cadence (days) input mapped to `admin.code_review.full_every_days`, default 7: when the review scope is window review, the periodic review automatically switches to a full-repo review once the last full run is at least this many days ago (or has never run — the first night after deployment runs full-repo once), clearing the ledger backlog and surfacing more issues in changed files; the watermark only advances on a coverage-complete wrap-up, and an incomplete cover keeps the next cycle falling back. `0` disables the fallback, so periodic reviews trust only the manual full-repo review on the project page; when the review scope is full-repo review the input is disabled with a not-applicable note. The switch on the second card, Regression testing, periodic full regression maps to `admin.regression.enabled`; when on, a full regression runs automatically once on the same cycle as the daily self-review, provided the project's `.fenix/verify.yaml` configures a `regression` section; the result lands in `.fenix/regression/last-run.json` for the Test regression facet to display. The regression is deduplicated within the same calendar day and is mutually exclusive with the implementer's wrap-up full suite, enforced by a host-level lock; the manual "Run full regression now" trigger on the project page is not bound by this switch. The long-running case threshold comes from `regression.long_test_threshold_seconds` in `verify.yaml`, default 8 seconds; it is part of the project's test system declaration and is adjusted in the `verify.yaml` editing entry of the project page's Verify panel, and this card offers no second place to write it.

Beneath the switch are runtime parameters keyed `verify.impl_code_review_timeout_sec` / `verify.impl_code_review_concurrency` / `verify.impl_code_review_effort`, defaulting to 600 / 4 / `low` respectively:

| Parameter | Description |
|------|------|
| Review timeout (seconds) | The per-request timeout for the ocr LLM, written into the run-level ocr provider configuration `custom_providers.fenix-impl.timeout_sec`, and **deterministically effective**; when unset, ocr uses its built-in 300s default, and in practice 8-way concurrency + 300s blows through the first-byte wait and causes widespread file-level timeouts. Numeric input, must be a positive integer, unit "seconds" |
| Review concurrency | The cap on concurrent ocr subtasks, mapped to `--concurrency`. In practice 8-way concurrency hitting the same provider gateway at once inflates first-byte latency past the timeout line, while 2-way clearly starves on large diffs, so the default is 4. Numeric input, must be a positive integer |
| Review effort | The ocr review effort preset, mapped to `--effort`, a dropdown of `low` / `medium` / `high`. `low` is faster and cheaper but lower on recall, a deliberate precision-first trade-off in ocr; `medium` is ocr's official default; `high` is a deep review |

**How they take effect**: `--concurrency` and `--effort` are **injected directly into the command line** by the framework when the review lane starts, which is lane command injection and deterministically effective, so the implementer never has to copy any command string; the review timeout is written into the run-level configuration and is equally deterministic. These defaults are all more conservative than ocr's official 300s / 8 / `medium`, preferring slow over broken, and you can raise them at any time.

At the top of the tab is a line of open-code-review environment status from `GET /api/quality/ocr-status`, probed by whether the `ocr` command is on PATH. When installed, it shows the version and enables the switch; when not installed, it shows an orange notice and a "One-click install" button, and the **switch is greyed out and unavailable**, which stops you from enabling a switch that would necessarily degrade and skip at runtime. Clicking "One-click install" calls `POST /api/quality/ocr-install`, and the backend runs `npm install -g @alibaba-group/open-code-review`, a fixed literal command with no user input concatenated and no privilege escalation; on success it re-probes and unlocks the switch, and on failure, for example EACCES from insufficient permissions, it returns 400 and surfaces the tail of the npm error, after which you can run `sudo npm install -g @alibaba-group/open-code-review` yourself and refresh the page. **The backend does not block saving `impl_code_review: true` while ocr is not installed**: an existing checked configuration should not fail to save because of an environment probe, and the runtime degradation semantics stay unchanged.

The Self-Evolution tab's internal key is `self-evolution`. It has two cards from top to bottom, and at the very bottom of the tab content is the **only** right-aligned Save button. Clicking it submits once and writes back both the `stale_code_selfheal` and `self_evolution` configuration sections under the user-level scope; neither card carries its own save button.

The first card is **stale code self-healing**, mapped to `stale_code_selfheal`. It holds the `enabled` switch, on by default, and `idle_confirm_seconds`, the consecutive idle confirmation seconds, default 600, with a note on the semantics: once the stale state, enabled, managed, and consecutive idle reaching the threshold are all satisfied, the daemon touches `.fenix/restart_request` to trigger a graceful restart; unmanaged projects do not self-heal and only keep the stale alert. Saving goes through the single button at the bottom of the tab, and invalid values such as non-booleans or non-positive-integer seconds are rejected by the backend with a readable error.

The second card is **suggested improvements**, carried by the new `SuggestedImprovementsPanel`. Its title, Suggested improvements, sits outside the card, structured like the first card, with a feature note beneath it. Inside the card are global configuration controls: the "Allow framework self-improvement" switch maps to `self_evolution.auto_accept`, off by default, with the switch and its name on the same line; "Max items analyzed per round" is a numeric input ranging 1..200, default 20, on its own line with the unit suffix items; each has a feature note below it. The user-level scope can save and write user-level configuration; under the project-level scope both controls become read-only with the notice "Global key; edit it under the user-level scope", and the bottom Save button then submits only the project-writable `stale_code_selfheal`.

Outside the configuration form there is a global action button, "Clear self-review content of all projects", styled as a solid red alert with white text and disabled under the project-level scope. After a second confirmation it calls `POST /api/evolution/clear-todo`, which truncates every discovered project's `.fenix/todo.md` to an empty file while keeping the file itself, clearing only that one self-review text; the item list below reads `items.jsonl` and is unaffected. The cleanup does not commit to git on behalf of each project either; the emptied result is committed together with the next daily self-review. Projects without `todo.md` count as skipped, a single project's failure does not interrupt the rest, and on completion it reports "Cleared N / skipped M / failed K".

Beneath it is the cross-project suggested improvements table with the column order project / date / category / issue / assessment / status / actions, sorted by ingestion time descending by default; status is shown through a label mapping, that is pending decision / no SPEC needed / draft generation failed / accepted / auto-accepted / rejected / acceptance failed. The More dropdown in the actions column offers view assessment / view SPEC draft / accept / reject, where reject is the dangerous item and both accept and reject require a second confirmation dialog; view assessment renders the full assessment text in a drawer, including the three judgments and the evidence; view SPEC draft switches between the proposal / design / tasks / spec documents. On mobile the table scrolls horizontally with the actions column pinned to the right, with no card-style degradation.

### Ops page (/activities)

The Ops page is the workbench for alert disposition. The Auto-Ops Records view shows the Administrator's activity timeline with disposition records and result tags; the Alert Records view lists unhandled escalation alerts and offers the "Mark handled" action. The banner at the top of the page totals the unhandled alerts across projects, and every alert carries the signal type and severity along with evidence and a recommendation.

![The Ops page: the disposition chain board and the auto-ops records](../../images/08-ops.png)

## Help page

The Help menu sits below Command Center and opens this documentation center. On desktop, the left side is the document tree with the selected item highlighted and the right side is the Markdown body; on mobile, meaning widths below 768px, the body moves to the top and you switch documents through a drawer opened by the "Document TOC" button at the top. The URL takes the form `#/help?doc=<name>`, so you can link straight to a specific document and nothing is lost on refresh or share; clicking in the tree and following relative links inside the body both switch documents in place.

![The Help page: a grouped tree on the left and the body on the right](../../images/08-help.png)

## Security boundary

The Dashboard binds only to `127.0.0.1` and is not exposed to the public internet. It also has no authentication, so do not expose the port to the public internet or to an untrusted internal network. Every API has path-traversal checks and error tolerance, so abnormal data never produces a 500.

## Related documents

- [Help center home](../README.md) — back to this help center
- [Core concepts and architecture](../getting-started/02-concepts.md) — the multi-project mechanism
- [Configuration reference](../reference/09-config.md) — the Dashboard settings page and its configuration key mapping
