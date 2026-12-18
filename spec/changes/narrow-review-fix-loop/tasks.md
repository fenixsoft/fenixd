## Deliverables

```yaml
- path: core/code_review.py
  kind: modify
- path: core/config.py
  kind: modify
- path: .fenix/config.template.yaml
  kind: modify
- path: core/agent_runner/maintenance_runs.py
  kind: modify
- path: core/agent_runner/prompt_builder.py
  kind: modify
- path: core/agent_runner/runner.py
  kind: modify
- path: core/code_fix.py
  kind: modify
- path: core/dashboard/data/config_admin.py
  kind: modify
- path: core/dashboard/data/code_review.py
  kind: modify
- path: core/dashboard/static/src/services/dashboard.ts
  kind: modify
- path: core/dashboard/static/src/pages/settings/components/QualityPanel.tsx
  kind: modify
- path: core/dashboard/static/src/pages/projects/components/QualityTab.tsx
  kind: modify
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: agents/code-review.md
  kind: modify
- path: agents/code-fix.md
  kind: modify
- path: tests/test_review_ledger_admission.py
  kind: new
- path: tests/test_code_review_dedup_similarity.py
  kind: new
- path: tests/test_code_review_recent_titles.py
  kind: new
- path: tests/test_code_fix_write_hygiene.py
  kind: new
- path: tests/test_agent_prompt_contract_code_review.py
  kind: modify
- path: tests/test_agent_prompt_contract_code_fix.py
  kind: modify
- path: docs/help/reference/09-config.md
  kind: modify
- path: docs/help/en/reference/09-config.md
  kind: modify
- path: docs/help/guides/07-governance-safeguards.md
  kind: modify
- path: docs/help/en/guides/07-governance-safeguards.md
  kind: modify
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: docs/help/en/guides/08-dashboard.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/review-ledger-admission.md
  kind: new
- path: spec/knowledge/domains/code-review-lane/_domain.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/code-review-items.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/code-review-agent.md
  kind: modify
- path: spec/knowledge/domains/code-fix-lane/code-fix-agent.md
  kind: modify
- path: spec/knowledge/domains/code-fix-lane/code-fix-lane.md
  kind: modify
- path: spec/knowledge/domains/code-fix-lane/codefix-digest-cost-metrics.md
  kind: modify
- path: spec/knowledge/index.md
  kind: modify
```

## 1. 台账准入门（core 侧）

- [x] 1.1 `core/code_review.py`：新增纯函数 `finding_admitted(finding, policy)` 与 `LEDGER_ADMISSION_VALUES = ("defect", "all")`、`_ADMITTED_MINOR_CATEGORIES = ("correctness", "security")`、`LEDGER_ADMISSION_DEFAULT = "defect"`；`defect` 档下 `regression-` 前缀豁免、归一化 severity ∈ {critical, major} 准入、minor ∧ category 归一化 ∈ 集合准入，其余不准入；`policy` 为 `all` 恒准入；非 dict 输入按不准入处理
- [x] 1.2 `core/code_review.py`：新增 `ledger_admission_config(project_root)`（沿 `severity_gate_config` 同款 fail-open 范式，经 `ConfigLoader.get_code_review_config` 读 `ledger_admission` 键）；`upsert_findings` 在 `_apply` 内计算指纹之前对每条发现调用 `finding_admitted`，不准入即 `skipped_admission += 1; continue`（不插入、不更新、不参与相似合并）；返回值新增 `skipped_admission`；有丢弃时 warn 一条（含 run_id、档位、条数），零丢弃不留痕；`_salvage_upsert_and_writeoff_anchor` 抢救路径同样透传 `skipped_admission`
- [x] 1.3 `core/config.py`：`get_code_review_config` 段新增 `ledger_admission` 键读取（限 `defect` | `all`，缺省 `defect`，非字符串或词表外回退缺省并沿既有配置告警通道留痕，口径同 `scope` 键）；`.fenix/config.template.yaml` 的 `admin.code_review` 注释段增该键说明（含缺省与两档语义、与 `severity_batch_gate_enabled` 的分工一句）
- [x] 1.4 `core/dashboard/data/config_admin.py`：`admin.code_review.ledger_admission` 缺省登记、合并视图、校验（词表外值 400，文案对齐 `scope` 键校验）；`core/dashboard/static/src/services/dashboard.ts` 的 `code_review` 配置接口增 `ledger_admission?: string`

## 2. 去重升级（相似合并）

- [x] 2.1 `core/code_review.py`：`upsert_findings._apply` 内按 `file` 建既有条目索引；精确指纹未命中时取同文件 `|line 差| ≤ 30` 的候选（按行距排序最多 50 个），用 `difflib.SequenceMatcher(None, normalize_title(新标题), normalize_title(候选 title 或 alias_titles 任一)).ratio()` 比对，≥ `WRITEOFF_TITLE_SIMILARITY_THRESHOLD` 即判同一问题
- [x] 2.2 `core/code_review.py`：相似命中走既有更新分支（刷新展示字段与 `last_seen_at` / `review_id` / `review_kind` / `reviewed_at`），MUST NOT 改写 `fingerprint` / `item_id` / `first_seen_at` / `status` / `spec_name`；新措辞追加进 `alias_titles`（去重、上限 5、超出丢最早）；命中 `resolved` / `ignored` 条目时 `recurrence_count += 1`（缺省视 0）且不重开；返回值新增 `merged_similar`（`updated` 的子集）；缺 `line` 的条目（`line` 为 0/None）不参与相似比对
- [x] 2.3 `core/code_review.py`：`resolve_snapshot` 的观测认领（`_claim_observations`）沿用精确指纹口径不变，不引入相似认领（快照核销宁锁勿白洗）

## 3. 审查提示词与已报标题对照

- [x] 3.1 `agents/code-review.md`：在「严重度」之后、「输出契约」之前新增「发现准入」段——只上报 critical/major，或 minor ∧ category ∈ {correctness, security}；`info` 不上报；导致错误行为的健壮性/一致性问题按 correctness 上报；风格、命名、注释与 docstring 准确性、与包内惯例或口径的一致性、防御性检查是否冗余、同值常量是否收敛、结构是否便于维护即使成立也不落盘；声明该段覆盖上文「审查维度」「严重度」的报告口径，输出契约、落盘纪律、429 处置、忽略标记不变；**不改动**五维审查维度列表与结果行模板（含 severity 枚举字面量）
- [x] 3.2 `agents/code-review.md`：同段增「已报标题对照」——引用占位符 `{recent_titles_path}`，要求上报某文件前先查该文件已报标题、指向同一问题（换措辞亦算）不报、派发子代理时内联该批文件的已报标题
- [x] 3.3 `core/agent_runner/maintenance_runs.py` + `core/agent_runner/prompt_builder.py`：`run_code_review` 派发前从台账生成 `.fenix/code-review/recent-titles-{run_id}.json`（`{file: [title…]}`，`last_seen_at` 近 30 天、任意 status、含 `alias_titles`、每文件最多 20 条按 `last_seen_at` 倒序、临时文件 + rename 原子写），detail 增 `recent_titles_path` 键，prompt_builder 单趟填充 `{recent_titles_path}`；生成失败降级为空文件并 WARNING、不阻断派发；run 收尾 finally 删除该文件，删除失败只 WARNING
- [x] 3.4 `tests/test_agent_prompt_contract_code_review.py`：新增「发现准入」段锚点与 `{recent_titles_path}` 占位符断言；既有五维列表、结果行模板 verbatim 断言保持通过

## 4. 修复器写入卫生

- [x] 4.1 `agents/code-fix.md`：在「提交与边界」之前新增「写入卫生」段——三条规则（默认不新增注释/docstring，例外仅 `fenix-ignore` 标记与 ≤1 行不含 item_id 的非显然行为说明；禁止新增或改写 `code-review item <id>` / `item <12 位十六进制>` 注记，既有注记不顺手清理；每条修复产品代码改动 ≤30 行，超出须在该条结果行 `reason` 说明），并声明它是「不允许顺手重构清单外代码」的量化补充
- [x] 4.2 `core/code_fix.py`：新增 `_scan_write_hygiene(project_root, base, tip, out_rows)`——对 `<base>..<tip>` 非 merge 提交、产品代码文件（排除 `tests/`、`*.md`、`.fenix/`、`dist/`、`node_modules/`、vendored 目录）的新增/改写行统计 `hygiene_comment_lines_added`（`#` / `//` / `/*` / `*` / `"""` / `'''` 起始或 docstring 块内；扣除 `[fenix-ignore:` 标记行）、`hygiene_item_id_annotation_lines`（正则 `code-review item [0-9a-f]{12}` 与 `item [0-9a-f]{12}`）、`hygiene_oversize_items`（按提交 `items:` 清单摊派，单条目提交精确、多条目按条数均分上取整，>30 行且结果行 `reason` 为空）；在批收尾产物硬门之后、合回判定之前调用，结果写批结果行（任一非 0 为 WARNING，否则 INFO）并累加进 `chain_rollup.hygiene_*` 三键；扫描异常吞并留痕「卫生核查未执行」，不影响合回与核销；`core.code_fix.read_progress` 透出三键（dashboard 读侧沿 `core/dashboard/data/code_review.py` 既有 fix_progress 转导原样透出）
- [x] 4.3 `tests/test_agent_prompt_contract_code_fix.py`：新增「写入卫生」段锚点断言；既有结果行模板 verbatim 断言保持通过

## 5. 入账统计与读侧

- [x] 5.1 `core/agent_runner/maintenance_runs.py`：`run_code_review` 落账后把 `{run_id, at, policy, inserted, updated, merged_similar, skipped_admission}` 原子写入 `.fenix/code-review/ingest-stats.json`（flock、覆盖写）；抢救落账路径同样写；`_log_lane_run_metrics` 增可选 `admission: dict | None` 参数转发 `_log_run_metrics`，使 run_metrics 行携带 `admission_skipped`（不传时行不带该字段，与 `toolface` 参数同款向后兼容）；`core/agent_runner/runner.py` 的 `_log_run_metrics` 增同款可选 `admission` 参数并在 metric_ctx 落 `admission_skipped` 键（沿 `toolface` / `latency` 双端参数先例，该方法为显式 kwargs 签名、usage_info 键白名单组装不透传，缺 runner 端改动则车道行无法携带该字段）
- [x] 5.2 `core/code_review.py` + `core/dashboard/data/code_review.py`：`read_progress` 增 `ingest_stats` 字段（文件缺失/损坏为 `null`），读侧转导不变
- [x] 5.3 `core/dashboard/static/src/services/dashboard.ts` + `pages/projects/components/QualityTab.tsx` + `locales/zh-CN.ts` + `locales/en-US.ts`：进度接口类型增 `ingest_stats`；审查卡片在有数据时显示次级文案「上轮入账：入 {inserted} / 相似合并 {merged} / 准入丢弃 {skipped}（档位 {policy}）」，中英双语键
- [x] 5.4 `core/dashboard/static/src/pages/settings/components/QualityPanel.tsx` + locales：代码质量卡在「周期性代码审查」开关下方增「台账准入」下拉（defect=仅缺陷 / all=全部），键 `admin.code_review.ledger_admission`，回填缺省 `defect`，`handleSave` 序列化，文案注明与修复节奏门限的分工

## 6. 测试

- [x] 6.1 `tests/test_review_ledger_admission.py`：覆盖 major 任意类别准入、minor 仅 correctness/security 准入（含大小写/空白归一）、info 不准入、`regression-` 豁免（含 `regression-long-test` + `low`）、`all` 档全准入、非 dict 发现不准入；`upsert_findings` 层断言台账无丢弃痕迹、`skipped_admission` 计数、warn 留痕（零丢弃不留痕）、`all` 档恒 0；配置读取器非法值回退缺省 + 告警；`config_admin` 校验词表外 400
- [x] 6.2 `tests/test_code_review_dedup_similarity.py`：覆盖措辞漂移合并（条目数不增、`alias_titles` 含新措辞、`fingerprint`/`item_id`/`status` 不变、`merged_similar`=1）、`resolved` 命中不重开且 `recurrence_count`=1、`open` 命中不计数、行距 80 不合并、相似度 0.40 不合并、别名表命中、别名上限 5、候选上限 50、缺 line 不比对、准入丢弃的发现不参与相似合并
- [x] 6.3 `tests/test_code_review_recent_titles.py`：覆盖对照文件生成（近 30 天过滤、任意 status、每文件 20 条上限倒序、含 `alias_titles`）、prompt 中 `{recent_titles_path}` 被填充、生成失败降级空文件不阻断派发、success 与 error 两条收尾路径均删除文件
- [x] 6.4 `tests/test_code_fix_write_hygiene.py`：覆盖夹带编号注记计数、`fenix-ignore` 标记行扣除、docstring 块内行计入、超限条目无 `reason` 计数有 `reason` 不计、多条目提交均分、测试/文档/vendored 排除、链 rollup 三批累加、扫描异常留痕不影响合回
- [x] 6.5 `tests/test_review_ledger_admission.py`：覆盖 `ingest-stats.json` 写入与 `read_progress.ingest_stats` 透出、文件损坏回 `null`、抢救落账路径同样写统计

## 7. 文档与知识页（按 /fenix-docs 开工：先读 ADR-409 与写作契约）

- [x] 7.1 `docs/help/reference/09-config.md` + `docs/help/en/reference/09-config.md`：`admin.code_review` 段增 `ledger_admission` 键（两档语义、缺省、回退、与 `severity_batch_gate_enabled` 的分工），中英同批
- [x] 7.2 `docs/help/guides/07-governance-safeguards.md` + `docs/help/en/guides/07-governance-safeguards.md`：审查车道治理节增「台账准入」小节（哪些发现进台账、丢弃计数在哪看）与「修复写入卫生」小节（三条规则与指标含义），中英同批
- [x] 7.3 `docs/help/guides/08-dashboard.md` + `docs/help/en/guides/08-dashboard.md`：质量页代码质量卡增「台账准入」下拉说明；审查卡片增「上轮入账」文案说明，中英同批；随后按 /fenix-docs 交付清单再生成 llms.txt 与 manifest.json 并跑 docs-lint
- [x] 7.4 `spec/knowledge/domains/code-review-lane/review-ledger-admission.md`（新建，含 knowledge 头 `capability=review-ledger-admission rev=1 sources=spec/changes/narrow-review-fix-loop`）：准入谓词、配置与回退、入口丢弃与计数、入账统计落盘与读侧、与 severity 门限的分工、代码锚点段；`_domain.md` 能力表登记新页、`spec/knowledge/index.md` 的 code-review-lane 能力数 20 → 21 并更新时间
- [x] 7.5 `spec/knowledge/domains/code-review-lane/code-review-items.md`：「指纹去重」规则改为两级去重（阈值、行窗、别名表、不重开、`recurrence_count`、`merged_similar`），溯源段登记本 SPEC；`code-review-agent.md`：增「发现准入与已报标题对照」规则与溯源
- [x] 7.6 `spec/knowledge/domains/code-fix-lane/code-fix-agent.md`：写权限与产物契约增写入卫生三条；`code-fix-lane.md`：增批收尾写入卫生核查（三指标、不阻断）；`codefix-digest-cost-metrics.md`：登记 `chain_rollup.hygiene_*` 三键与 `admission_skipped` 指标口径；各页溯源段登记本 SPEC
