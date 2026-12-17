# Switching the dsh execution channel

> Last updated: 2026-12-16 ｜ Applies to: ≥ v0.2.31

This runbook covers the steps and troubleshooting for switching the agent execution channel from `claude` to `dsh` (DeepSeek's official CLI) and back, plus how to run the real acceptance test and read its report. For the architecture background of the adapter layer see ADR-271 (`spec/knowledge/adr/ADR-271-pluggable-agent-harness.md`). The components involved:

| Component | What it delivers |
|---|---|
| harness protocol layer | The unified adapter interface (protocol/claude_adapter/one_shot), shared by the `claude` / `dsh` channels |
| dsh-bundle | Tool mapping / model patch / fake-endpoint fixtures |
| DshAdapter | spawn / in-flight detection / event projection / the three observability pieces |

**Boundary**: neither this runbook nor the acceptance chain flips any default. Whether the default of `agent.harness` flips from `claude` to `dsh` is decided by the user on the basis of the acceptance report (see section six of the report template at the end); the flip itself is a later one-time micro-change.

## Version compatibility table

| Component | Pinned version | Notes |
|---|---|---|
| dsh CLI | **≥ `0.2.2-rc.1`** (lower bound) | The compatibility floor is enforced by the framework's built-in version check (no configuration key); anything at or above the floor (including higher rc and stable releases) is accepted, anything below fails fast |
| fenix-dsh-bundle | Upgraded in step with the dsh runtime | Upgrading dsh requires upgrading the Bundle in step and retesting (`npm install` + full smoke) |
| Node.js | 18+ | dsh runtime |

## Switching from Claude Code to dsh

### 1. Bundle installation

Follow the installation section of `dsh-bundle/README.md` (three steps, idempotent and re-runnable):

```bash
# 1) Install dependencies in the Bundle directory (npm installs the exact peer version automatically)
cd <repo>/dsh-bundle && npm install

# 2) Mount into a custom profile in link: form (DSH_HOME isolated deployment example)
DSH_HOME=$DSH_HOME dsh --profile fenix --from-default-profile headless   # Creates the profile on first run
DSH_HOME=$DSH_HOME dsh plugin --profile fenix add "link:<repo>/dsh-bundle"
# Also confirm (append if missing) that dsh.profile.bundles in $DSH_HOME/profiles/fenix/package.json contains "fenix-dsh-bundle"

# 3) Verify the mount
DSH_HOME=$DSH_HOME dsh --profile fenix --dump-config | grep fenix
```

**Checkpoint**: the `--dump-config` output shows three inserts and each override entry. If you only see the `fenix-model-config` sections and **no `headless-runner` section**, the Bundle is not mounted: the headless loader will wait forever (see troubleshooting 3.4).

### 2. Configuration switch

Configure it in the project's `.fenix/config.yaml` (all of the keys below are hot-loaded: `resolve_adapter_from_config` re-resolves on every dispatch, so a change takes effect on the next run with no daemon restart):

```yaml
agent:
  harness: dsh          # Valid values: claude | dsh (single source: core/agent_runner/harness/__init__.py)
  dsh_profile: fenix    # Defaults to fenix (the name agreed on in the Bundle README)
  # dsh_home: /path     # Optional; empty by default = inherit the process environment. Use this key for a DSH_HOME isolated deployment
  # dsh_api: anthropic-messages
  #                     # Optional; required when the provider chain points at an Anthropic endpoint (baseurl contains /anthropic),
  #                     # because the default would request that endpoint with the OpenAI shape and the protocol mismatch cuts the stream with TRANSPORT (a WARNING is printed at startup)
```

### 3. Health check confirmation

```bash
# Channel-level health gate (version allowlist + Bundle mount probe); any one of the three commands works:
python3 -c "from core.agent_runner.harness import resolve_adapter; \
resolve_adapter('dsh', {'agent': {'harness': 'dsh'}}).check_health(); print('OK')"

# Or rehearse with the acceptance script's accept self-check (credentials / health gate / claude baseline CLI, all items, zero real calls):
python3 bin/dsh_acceptance.py accept

# Or a credential-free fake-endpoint smoke (all three lanes end to end, ~10 seconds):
python3 bin/dsh_acceptance.py smoke
```

**Checkpoint**: all three should succeed with no stderr errors. From then on every daemon dispatch runs `check_health()` automatically in its prelude; if the health gate fails, that round fails fast into a channel-switch disposition instead of spawning in a broken state.

## Switching back from dsh to Claude Code

### 1. Configuration switch back

```yaml
agent:
  harness: claude
```

This is hot-loaded as well. **In-flight runs are not affected**: each run's adapter is resolved and held at dispatch time, so an in-flight dsh run keeps going on the dsh channel until it wraps up and is not interrupted by the configuration switch. This is the existing drain semantics: a configuration switch only affects later dispatches and never cuts off in-flight processes.

### 2. Drain confirmation

When you need to clear in-flight dsh runs immediately (for example, a Bundle failure that needs to be stopped), handle it with the planned-restart drain semantics:

```bash
# Observe in-flight: dashboard active_runs or the process tree
ps -ef | grep "dsh.*headless" | grep -v grep

# Gentle path: wait for in-flight runs to wrap up naturally (run_timeout_seconds as the backstop); new runs already go to claude meanwhile
# Urgent path: planned restart (supervisor SIGTERM → drain window → restart; window agents.run_drain_max_seconds, 60s by default)
```

**Checkpoint**: the `harness:"dsh"` marker appears only on the dsh projection line (the first init event of a dsh run's run jsonl carries `"harness":"dsh"`); the claude channel is native stream-json and has no such field. After switching back, the first line of a newly dispatched run's jsonl (the newest file under `ls <project>/.fenix/runs/`) should no longer carry the `"harness":"dsh"` marker.

### 3. Bundle uninstall (optional, only when abandoning dsh entirely)

```bash
DSH_HOME=$DSH_HOME dsh plugin --profile fenix remove fenix-dsh-bundle
```

When `agent.harness: dsh` but the Bundle is not mounted, the dispatch prelude health gate fails fast (check_health reports the Bundle mount probe failure with repair instructions attached) and never silently falls back to claude; when switching back, always change the configuration, do not just uninstall the Bundle.

## Troubleshooting

### 3.1 Version drift (health gate refuses after a dsh upgrade)

**Symptom**: `check_health()` reports a version below the floor (for example `dsh 版本 '0.2.1' 低于最低兼容版本 0.2.2-rc.1`). Versions above the floor (including higher rc) are no longer blocked by the gate; the gate only refuses drift below the floor.

**Disposition**: the floor is a design decision (it guards against event stream schema drift) and has no configuration exemption. Proceed in order:

1. The reported version is **below the floor** → upgrade dsh: `npm install -g @deepseek-ai/dsh@0.2.2-rc.1` (or a higher version); versions above the floor are already accepted and need nothing.
2. To raise or lower the floor, change `DSH_MIN_VERSION` (a code change, so it goes through a SPEC) and update the version compatibility table in the dsh-bundle README in step.
3. As a temporary stop-gap: switch back to `agent.harness: claude` (hot-loaded) and switch again once the version is ready.

### 3.2 429 same-instant pile-up (real model rate limiting)

**Symptom**: during the real acceptance run (`accept --go`), several lanes running concurrently hit provider rate limiting; the telltale sign is that failures cluster in the same time window (such as the daily network outage window or the on-the-hour quota reset).

**Disposition**:

1. Handling 429 belongs to the provider chain layer's existing mechanisms (circuit/failover); an acceptance lane timing out is not exempted from a rate-limit failure: when the `error` in the `accept --go` evidence has the 429 shape, check the provider chain configuration (`llm.providers` multi-route failover) first, then re-run.
2. Shift the time: re-run `accept --go` outside the known outage windows (this repository's deployment has had a network outage window around 04:30 daily).
3. The fake-endpoint smoke does not depend on real credentials, so 429 has nothing to do with it; treat a smoke failure as a product defect and investigate it that way.

### 3.3 Projection anomalies (non-zero event projection counts / bad events)

**Symptom**: the projection counts in run_metrics are abnormal: any of the four `bad_events` categories (`json_parse_failed`/`json_shape_mismatch`/`unknown_type`/`over_limit_truncated`) is non-zero, or `events_received_unknown` is growing.

**Disposition**:

1. First pull the raw event dump for a side-by-side reconciliation: `<project>/.fenix/runs/<run_id>.dsh-events.jsonl` (the input source of truth for the projection layer).
2. `unknown_type` is non-zero → the dsh version's event schema drifted (a new event type is not in the vocabulary): check whether the dsh version is still on the allowlist; if it drifted, go back to the 3.1 disposition.
3. `json_parse_failed` / `json_shape_mismatch` is non-zero → the event stream was truncated or polluted, or a line is valid JSON but not an object (a scalar or an array): a one-off occurrence can be re-run and observed; if it reproduces consecutively, open it as a product defect (attach the dump file).
4. Projection observation is a side-channel duty (a counting failure does not block projection), so a projection anomaly by itself does not fail the run, but the acceptance verdict (`evaluate_agent_lane`) fails loud and section two of the acceptance report shows it as is.

### 3.4 Health check failure / headless hang

**Symptom**: `check_health()` reports a Bundle mount probe failure; or the dsh headless process starts but produces no events until the run times out.

**Disposition**:

1. `--dump-config` has no `headless-runner` section → the Bundle is not mounted; go back to step 1 of the first section and reinstall. Known form: when bundles lack the headless-runner injection, the headless loader `await`s forever (an infinite hang) and the run can only be reaped by the `run_timeout_seconds` timeout.
2. `dsh` is not on PATH → `npm install -g @deepseek-ai/dsh@<allowlisted-version>` (same as the repair instructions in the accept self-check).
3. Clean up leftover process groups: the acceptance script's timeout backstop already harvests process groups in two stages (SIGTERM→SIGKILL); for a manual backstop, run `pkill -f "dsh.*headless"` and confirm with `ps` that the count is zero.

## Acceptance run guide

The real end-to-end acceptance run (real model calls) is **initiated by the user**; the agent only completes the rehearsal and places the signal (the `.fenix/todo.md` human queue). Commands:

```bash
# Rehearsal (zero real calls; continue only when the self-check is all green)
python3 bin/dsh_acceptance.py accept

# Real run (explicit --go by a human; refused if the self-check has not passed)
python3 bin/dsh_acceptance.py accept --go
```

Prerequisites (checked by the `accept` self-check; any missing item is listed with repair instructions):

| Check | Requirement |
|---|---|
| dsh available | Found on PATH and the version is on the allowlist |
| provider chain credentials | At least one `llm.providers` entry has both baseurl and apikey (values are masked throughout) |
| dsh health gate | Version allowlist + Bundle mount probe pass |
| claude CLI | Found on PATH (used by the baseline lane; skippable with `--no-claude-baseline`) |
| Temporary fixture writable | The system temp directory allows creation and deletion |

Estimated duration: 4 lanes (claude baseline implementer + dsh implementer/verifier/judge) × a 900s per-lane timeout cap; in practice usually under 10 minutes. The report lands in `.fenix/verify-evidence/dsh-primary-acceptance-switch/dsh-acceptance-real-*`.

Fixtures are created for the run and discarded (temporary directory + unique prefix `dshacc-<timestamp>-<random>`, with finally cleaning up automatically, run artifacts included). Manual cleanup backstop (only needed when the script aborts abnormally while debugging with `--keep`):

```bash
# 1) Remove fixture directories by their unique prefix (see meta.prefix in the accept/smoke output)
rm -rf /tmp/dshacc-*          # Coarse cleanup: every acceptance fixture in this machine's temp area
# 2) Confirm ~/.dsh has no fixture leftovers
ls ~/.dsh | grep dshacc       # Should print nothing; if it does, delete the matching profile/sessions entries by prefix
# 3) Confirm zero pollution of the real project registry: acceptance fixtures never write the registry (built in-process, isolated); if
#    you see dshacc- prefixed entries in .fenix/registry, that is an anomaly; retire them with the orphan-instance procedure
```

## Acceptance report template

The report produced by `accept --go` is section-by-section isomorphic to the template below (`render_report_md`); the fake-endpoint smoke report has the same shape, except that section four carries a fake-endpoint evidence column. **The flip decision accepts real evidence only**: any gap between fake-endpoint evidence and real model behavior must be checked against `accept --go` output.

```markdown
# dsh 通道验收报告（accept）

- 生成时间：<UTC ISO8601>
- 夹具前缀：`dshacc-<ts>-<rand>`（即测即弃，已清理）
- 判定：**PASS/FAIL**（fail-loud：任一检查不过即 FAIL）

### 各车道终态
| 车道 | 终态 | 在飞判定 | turns | session | 耗时(s) |
|---|---|---|---|---|---|
| claude-implementer（基线） | result | ✓ | <n> | 有 | <s> |
| implementer | result | ✓ | <n> | 有 | <s> |
| verifier | result | ✓ | <n> | 有 | <s> |
| judge | returncode=0 | ✓ | - | - | <s> |

### 投影计数与坏事件统计
| 车道 | final 收到 | 投影各类型 | 坏事件（解析失败/未知类型/超限截断） |
|---|---|---|---|
| implementer | ≥1 | {"session":1,"tool_call":<n>,...} | 0/0/0 |
| verifier | ≥1 | {...} | 0/0/0 |
| judge | -（one-shot 通道不落投影） | - | - |

### usage 降级情况
| 车道 | usage_source | input | output | cost_usd |
|---|---|---|---|---|
| implementer | available/降级形态 | <n> | <n> | <n or null> |
| verifier | ... | ... | ... | ... |
| judge | -（judge 通道不落 run usage） | - | - | - |

### 耗时对比 claude 基线
| 车道 | dsh(s) | claude(s) | 倍率 |
|---|---|---|---|
| implementer | <s> | <s> | <ratio> |
（基线不可用时本节标注 **unavailable** + 原因，不伪造对比结论）

### 产物硬门结果
| 车道 | 结果文件 | result gate selfcheck |
|---|---|---|
| implementer | `<worktree>/.fenix-run-result.json` | PASS |
| verifier | ... | PASS |
| judge | -（judge 通道无结果文件产物） | - |

### 默认值翻转决策申请

> 本段为**决策申请**，不是决策。`agent.harness` 缺省值是否由 `claude` 翻转为
> `dsh` 由用户依据本报告裁决；翻转属后续一次性微变更（config 缺省值 +
> ADR-271 补记），不在验收链路自动化范围内。

- 建议：<证据齐备，可进入真实验收或由用户裁决翻转 / 存在失败项，不建议翻转>
- 影响面：<耗时对比见第四节；假端点证据与真实模型行为差异需以真实证据复核>
```

## Cross-references

- ADR-271 pluggable harness abstraction: `spec/knowledge/adr/ADR-271-pluggable-agent-harness.md`
- Acceptance script: `bin/dsh_acceptance.py` (three modes: fixture/smoke/accept)
