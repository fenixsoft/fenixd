# 孤儿草案滞留后被 HEAD 超越：评审否决冻结的人工撤销路径与告警联动边界

## 背景

2026-12-16 排查 SPEC `add-payload-authoring-and-verify-wip-isolation` 长期 blocked、tasks 0/23 的成因，并按 arbiter 六次一致结论人工执行 `abandon`。该 SPEC 暴露了一条完整的失效链：注册写错文件 → 孤儿滞留 → 期间 HEAD 已落地同方案 → 补注册后评审否决冻结 → 决策面悬空 → arbiter 每次重启重派空转。

## 结论

**孤儿草案的失效模式与识别**

- SPEC 工件已 git 提交但注册被写进主树根 `STATE.md`（非权威 `.fenix/STATE.md`，daemon 只读后者）时，该 SPEC 对 Dashboard / PM Engine 完全不可见、不可调度，且**不会被任何通道自动接管**：孤儿自动接管要求「无 STATE 条目 + 含 `verification-report.md` + 滞留 ≥72h」，草案没有该文件。每日滞留盘点日志会以「孤儿目录」形式连续暴露但只暴露不处置。
- 识别指纹：`spec/changes/<名>/` 在盘、`.spec.yaml` 的 `created` 日期与 `.fenix/STATE.md` 条目的 `created` 相差数周（STATE 条目日期 = 补注册日期，不是起草日期）。
- 孤儿滞留期间 HEAD 可能已经以别的 SPEC 落地了同一方案。**补注册一份 aged 草案前，先对其 proposal 的前提断言逐条对 HEAD 核实**；前提被证伪的草案进入评审必判 `rejected/substantive`，累计达 `MAX_REJECT_REDO = 2`（`core/pm_engine/spec_review.py`）即 `freeze_for_human` 机器冻结，同时在飞的 admin run 全部 `frozen-terminated`。
- 注册路径护栏已存在：`.gitignore` 排除 `/STATE.md` 与 `/.STATE.md.lock`（提交 b6d670467），交互会话误生成的根目录副本不会再入库。

**评审否决冻结的出口与「决策面悬空」**

- 冻结的唯一出口是人工三选：修订后解冻重评 / 担责放行 / 撤销（`spec-review-recovery` 能力页）。arbiter 不得代行（B2 禁项）、不得改写 proposal/design、不修订直接解冻必确定性再驳回。
- 携三选一键的 `spec-review-rejected` escalation 告警若被标记 `handled=true` 而 `action_taken=null`，告警面出口即消失：`POST /api/alert-resolve` 对已 handled 告警返回 409（`core/dashboard/routes/alert_routes.py` `_api_alert_resolve`）。此时撤销须走 **spec 级人工路径** `POST /api/spec-delete?project=<名>&spec=<名>`（`core/dashboard/routes/spec_routes.py` `_api_spec_delete`），它与裁决 `_exec_abandon` 共用底层 `soft_delete_spec`；`bin/fenix_cli.py` 没有 abandon 子命令。写端点仅在配置了 `FENIX_DASHBOARD_TOKEN` 时需要 `X-Fenix-Token`。

**`soft_delete_spec` 的行为契约（spec 级删除路径实测）**

- 同步路径（无在跑 run）返回 200 `{ok, archived: true, archive_path}`；有在跑 run 时写 `spec_delete_request.json` 走 202 异步由 daemon 消费。
- 目录迁至 `spec/archive/<名>-<Unix秒>/`（无日期前缀 = 软删除通道指纹；带日期前缀 = `archive_spec` 归档通道），STATE 条目移除。
- 移动成功后**立即** `commit_archive_move`（`core/dashboard/data/spec_archive.py`）：只 commit 不 push，提交信息 `[fenix] archive: <名> 归档入库`，作者为 daemon 的 git 身份；push 由后续 SPEC push 携带，属人工闸门。
- 联动关闭该 spec 名下未处理告警，但**仅 `kind=escalation` 与 `kind=signal`**（`core/admin_store.py` `close_alerts_for_deleted_spec`），署名 `handled_by=spec-softdeleted`。`kind=disposition` 记录（admin run 的「处置中」过程留痕）按设计不联动——它们不在 Dashboard 任何待办视图内、不触发 24h 超龄催办（催办只看 escalation），保留不影响任何调度，无需手工处理。
- 删除后 `/api/specs/<名>` 仍返回 200（归档文档回读/墓碑形态），活跃列表不再包含；`fenix_process.py <名>` 退出码 1「未找到」。

**arbiter 回扫重派与止血**

- 仍 `pending` 的 `manual-intervention` escalation 是 daemon 每次重启启动回扫重派 arbiter 的触发源；SPEC 被机器冻结且 arbiter 命中 B2 时，每次重派都只产同结论裁决包（本例 6 次、累计 $7.03、0.84–2.2M token/次）。
- 止血方式 = 软删除：联动关闭触发源 escalation 后重派停止（`escalation_chain_state.json` 中该 spec 的签名计数器会残留，属无害陈旧状态）。
- 已登记的框架缺口（`.fenix/todo.md`）：`choice 升级告警无裁决收口护栏`（:1682）、`arbiter 回扫重派判重`（:1687）、`arbiter-alert-sidecar-summary-truncation`（:1568）。

## 证据

- 起草提交 `f74f5f7b6`（2026-11-12）；超越方案的 HEAD 提交 `988f0e9dd`（2026-12-06，`_draft_choice_payload` 见 `core/admin_auto_exec.py:598,778`，面板编辑器 `useAlertAdjudication.tsx:26-47,265`，快照 worktree `core/pm_engine/verification/pipeline.py:442`、`serving.py:123`）。
- 两轮评审否决 run：`spec-review-…-8010e6-1797240700`、`-7321ed-1797240839`（均 `rejected/substantive`）；结果文件 `.fenix/spec-review/add-payload-authoring-and-verify-wip-isolation/.fenix-run-result.json`。
- 六次 arbiter 台账：`.fenix/arbiter_ledger.jsonl` 中 `spec=add-payload-authoring-and-verify-wip-isolation` 条目；归档转录 `.fenix/runs/archive/arbiter-add-payload-authoring-and-verify-wip-isolation-1797{240869,245003,261941,385385,392314,398885}.jsonl`。
- 告警：触发源 escalation `50dc704871ee`（软删除后 `handled_by=spec-softdeleted`）；被无裁决收口的三选 escalation `237ed9a7a03e`（`handled=true`，`action_taken=null`，2026-12-16T01:34:38Z）。
- 补注册与清理：admin run `1797240237`（注册）、`1797240257`（清理根 `STATE.md`，处置留痕 `.fenix/admin_disposition-admin-add-payload-authoring-and-verify-wip-isolation-1797240257.json.failed`）。
- 撤销执行：`curl -X POST 'http://127.0.0.1:8787/api/spec-delete?project=fenixd&spec=add-payload-authoring-and-verify-wip-isolation'` → 200，归档至 `spec/archive/add-payload-authoring-and-verify-wip-isolation-1797409651/`（9 文件）；归档提交 `e1efffc0d`。
- 相关能力页：`spec/knowledge/domains/spec-lifecycle/spec-review-recovery.md`、`spec/knowledge/domains/admin-ops/spec-softdelete-alert-linkage.md`。
