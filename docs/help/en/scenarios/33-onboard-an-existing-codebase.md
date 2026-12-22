# Onboarding an existing codebase

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

Before onboarding an existing codebase, the repository conventions, the verification contract, and the knowledge entry point need to be ready. Using the team bookmark wall repository as an example, this page walks through the onboarding preparation and how to write `verify.yaml`, and explains how to choose the first SPEC.

## Onboarding preparation

Suppose the repository you are onboarding is the existing "team bookmark wall" codebase: it can already submit links, titles, and tags, and it has both a page and an HTTP API. `/fenix-setup` can be run repeatedly; it checks dependencies, completes the skeleton, and starts the daemon. Before you press it, though, go through the preparation items once and the first SPEC will go much more smoothly.

### 1. Repository and runtime environment

- The project is itself a git repository, the current workspace is clean (no uncommitted changes), and the default branch can be branched from and used to create worktrees normally;
- Local dependencies are ready, including Python 3.10+, Git, and systemd, plus the Claude Code CLI; for the full list see [Quick start](../getting-started/01-quick-start.md);
- Starting onboarding from a clean commit is recommended, so that you can roll back by branch if something goes wrong.

### 2. CLAUDE.md / AGENTS.md conventions

Write a `CLAUDE.md` in the repository root that spells out the conventions the team wants agents to follow. It is read by both the interactive session and the agents the daemon dispatches, and it is the single source of project conventions. It should cover at least:

- How to build locally and how to run the tests;
- Directory and module boundaries, naming, and code style;
- Which directories or operations not to touch;
- Pointers for index-first and knowledge backfill, stating that before taking on troubleshooting, a project proposal, or implementation you read `spec/knowledge/index.md` first; conclusions worth keeping are delivered to `spec/knowledge/_inbox/`.

If the team also uses the dsh channel, put an `AGENTS.md` in the repository root as a symlink to `CLAUDE.md` so that dsh and Claude Code read the same set of conventions; with Claude Code only, the single `CLAUDE.md` is enough. Never write API keys or passwords into it.

An example `CLAUDE.md` for the team bookmark wall:

```markdown
# Project conventions

- The frontend lives in web/ and the API in app/; build: npm run build; tests: npm run test
- Bookmark data is read and written only through the API and the persistence layer; never edit the data files directly to bypass validation
- Before taking on troubleshooting, a project proposal, or implementation, read spec/knowledge/index.md first; skip if the directory does not exist
- Deliver troubleshooting or project-proposal conclusions worth keeping to spec/knowledge/_inbox/; if the directory does not exist yet, hold off and do not create it yourself
```

### 3. verify.yaml

The verification contract lives in `.fenix/verify.yaml` at the project root and is committed with the repository. Do not leave it in the all-commented template state: the template state means "not yet decided", and when the first SPEC enters implementation or the ready stage the framework will flag the contract as undecided and may invoke the Administrator to draft it for you. `/fenix-setup` does not overwrite an existing `verify.yaml`, so you can write it first and run setup afterwards. How to write it is covered in the next section.

### 4. Knowledge index

- When the repository already has `spec/knowledge/index.md`, confirm it is up to date; the agent reads it first, index-first;
- When there is no `spec/knowledge/` directory, you do not need to create it by hand or force capability pages into existence; the agent silently skips index-first when taking on tasks, and the team conventions can live in `CLAUDE.md` for now. After the first SPEC is archived, archive distillation starts building capability pages;
- If a large body of historical archives needs to be distilled in one go, follow the backfill procedure in [Knowledge source of truth](../reference/14-knowledge-atlas.md).

### 5. Run /fenix-setup

When everything is ready, run:

```text
/fenix-setup
```

The command checks dependencies, completes the `.fenix/` skeleton and configuration (safe to rerun), detects the build artifact paths and generates the project description, and then starts the Fenix Harness daemon under systemd. When it finishes, use `/fenix-status` to confirm that the status is readable and the daemon is running.

## Writing verify.yaml

The top level of `.fenix/verify.yaml` is a plain field mapping with no wrapper. It declares to the framework how to build, how to start the system under test, and when it counts as ready, corresponding to the three sections `prepare`, `serve`, and `ready`. The verification pipeline runs them in order before each verification round and rewrites every scenario address to the instance started this time, ensuring that what gets tested is a fresh build rather than stale artifacts from the last run or an old instance that lives on the main tree.

Key points about the fields:

- `prepare` is an optional list of build steps. Each step has `run` (a string runs through the shell, a list runs as an argument array) and an optional `cwd` (relative to the project root, which is the default). A build failure is handled as a verification environment error and is not judged a product defect.
- `serve` decides how the system under test is started. With `kind: static`, `root` names the root directory of the URL space (relative to the project root); with `kind: command`, `cmd` starts a long-running command, the port is written as the `{port}` placeholder, the framework allocates a free port and substitutes it before starting, and it also exports `FENIX_VERIFY_PORT`.
- `ready` is the readiness probe. `url` is the path relative to the system under test, `expect` is the expected 2xx status code (default 200), and `timeout` is the seconds to wait (default 60). After the probe passes, the framework requests a random nonexistent path as a discrimination self-check: if the response is exactly the same as the probe's, typically a single-page application falling every path back to the same page, the probe has no discriminating power and readiness is judged failed. So do not use a path that the frontend router catches or a `/#/...` hash route as the probe; probe a real API endpoint instead.
- Paths are always written relative to the project root. Never write `cwd`, `serve.root`, and the like as absolute paths or paths containing `..`; `serve.root` also must not point at the project root itself or `.fenix/`.
- A pure `cli` scenario set can write only `prepare` and needs neither `serve` nor `ready`; when web or api scenarios are included, `serve` must be valid.

For the full field constraints and optional sections (such as the full regression `regression`), see [Verification system](../guides/05-verification.md) and [Configuration reference](../reference/09-config.md).

### Case 1: web application (static frontend)

If the repository is a frontend application that produces static files when built, `serve` uses `static` mode to serve the artifact directory directly. The contract can be written like this:

```yaml
# .fenix/verify.yaml (pure frontend web application)
prepare:
  - run: npm install --no-audit --no-fund
    cwd: web
  - run: npm run build
    cwd: web

serve:
  kind: static
  root: web/dist

ready:
  url: /
  expect: 200
  timeout: 60
```

Notes:

- `prepare` installs dependencies before building, so that a build never uses stale dependencies after `package.json` gains a new one;
- `serve.root` is the root of the URL space, not "the build artifact directory" as such. If the application is accessed under `/dist/...`, `root` must be the parent of `dist`; in the example above the application is accessed at `/`, so `web/dist` is right;
- In `static` mode the framework's built-in static server serves `root` and allocates a free port automatically; if your static hosting also falls unknown paths back to the home page, `url: /` cannot pass the discrimination self-check, so you need to switch to a real API endpoint or move to a command-based service with a health check.

### Case 2: api service (long-running command)

If the repository is a long-running service that exposes an HTTP API, `serve` switches to starting with `command`. The contract can be written like this:

```yaml
# .fenix/verify.yaml (API service)
prepare:
  - run: python3 -m pip install -r requirements.txt

serve:
  kind: command
  cmd: python3 -m uvicorn app.main:app --host 127.0.0.1 --port {port}

ready:
  url: /api/health
  expect: 200
  timeout: 60
```

Notes:

- The framework replaces `{port}` in `cmd` with the free port it allocated, so the instance never fights the long-running service on the main tree for a port; do not hardcode 8787;
- `ready.url` probes a real health check endpoint, `/api/health` in the example above; do not probe the root path and hope for the best; `expect` only supports 2xx, and 4xx/5xx wait until the timeout;
- For a slow-starting service you can raise `timeout` appropriately.

### Projects like the bookmark wall with "page + API in one repo"

The team bookmark wall has both a page and an HTTP API, so merge the two into one contract. `prepare` builds the frontend, `serve` uses `command` to start the backend that serves both the page and the API, and `ready` probes a real API endpoint rather than a page path that the frontend router would catch.

```yaml
# .fenix/verify.yaml (team bookmark wall, page + HTTP API)
prepare:
  - run: npm install --no-audit --no-fund
    cwd: web
  - run: npm run build
    cwd: web
  - run: python3 -m pip install -r requirements.txt

serve:
  kind: command
  cmd: python3 -m uvicorn app.main:app --host 127.0.0.1 --port {port}

ready:
  url: /api/health
  expect: 200
  timeout: 60
```

Once written, add `.fenix/verify.yaml` to version control. You can later view and edit it on the "Verify" tab of the Dashboard Settings page, which validates the YAML before saving.

## Choosing the first SPEC

The goal of the first SPEC is **to verify, at minimum cost, that the whole chain works on your existing repository**. The build passes, the instance starts, the readiness probe passes, the web and api verification scenarios run, and the approval push lands.

So pick a small requirement that meets all of the following:

- The user can see it directly on the page or verify it directly through the API;
- The change is concentrated in one place in the existing code, touches no data structure migration, and rewrites no core module;
- No more than 3 verification scenarios are expected, which fits fast-track.

For the team bookmark wall repository, the first SPEC can simply be "filter by tag":

```text
/fenix-new --fast-track Add a "filter by tag" feature to the team bookmark wall: add a tag filter at the top of the bookmark list page, clicking a tag shows only bookmarks with that tag, and clearing the filter returns to all bookmarks; the backend provides a query API that filters by tag
```

It only changes the existing list page and query API and migrates no data; verification uses both a web scenario (click a tag and watch the list) and an api scenario (query the API by the tag parameter), which exercises all three sections of `verify.yaml`: build, serve, and ready. If verification shows that the instance does not start or the readiness probe fails, fix `verify.yaml` as prompted first and then let the SPEC verify again; do not force a status change to skip verification.

After the first SPEC is pushed, hand cross-module requirements such as member permissions or data model changes to the full standard loop; see [Route walkthrough](34-walk-through-three-routes.md) and [Small change scenario](30-make-a-small-change.md).

## Expected results

- The repository root has a `CLAUDE.md` (plus an `AGENTS.md` pointing to it when the dsh channel is used) whose content covers how to build and test, directory boundaries, and the knowledge discipline, and contains no secrets.
- `.fenix/verify.yaml` is written and committed, not an all-commented template; the "Verify" tab of the Dashboard Settings page opens it normally without an undecided-contract prompt such as "contract template state"; the rest of the `.fenix/` runtime content is ignored by gitignore and will not be committed by mistake.
- `/fenix-status` returns the status normally; the Dashboard project card shows "Running" (hosted by the supervisor), and the project description has been generated.
- The first SPEC `bookmark-tag-filter` has `mode: fast-track` in its .spec.yaml and is visible in the Dashboard and `/fenix-status`; after completing the loop its status reaches `pushed`.
- In the verification report both the web and api scenarios pass, with evidence coming from the instance built fresh and started this time; the bookmark list page on the main branch can filter by tag, and the HTTP query API returns filtered bookmarks.
- If the repository had no `spec/knowledge/` before, no directory appears out of thin air now either; only after the first SPEC is archived does knowledge distillation start building capability pages from the archived content. For the archiving and distillation entry points see [After push](35-after-push.md).
