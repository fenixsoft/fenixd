# code-fix 修复 agent

<!-- knowledge: capability=code-fix-agent rev=4
     sources=spec/archive/2026-09-26-add-code-review-auto-fix,spec/archive/2026-10-03-add-codefix-targeted-retry,spec/knowledge/_inbox/done/memory-distill-unspec-landed-rules.md,spec/changes/narrow-review-fix-loop -->

一等公民 agent 类型 `code-fix`：在隔离 worktree 内逐条修复审查台账条目并落盘处置结果。

## 规则

### 类型注册
- `code-fix` 在全部注册点保持一致，缺任一即实现不完整：`core/agent_runner/prompt_builder.py` 的 `AGENT_PROMPT_FILES` 含 `"code-fix": "code-fix.md"`；`core/agent_runner/run_files.py` 的 `RUN_ID_AGENT_PREFIXES` 含 `("code-fix-", "code-fix")`；`core/config.py` 的 `KNOWN_AGENT_TYPES` 含 `"code-fix"`；`.fenix/config.template.yaml` 的 `agents.models` 含 code-fix 模型分配示例；框架根 `agents/code-fix.md` 提示词文件存在。
- run_id 前缀归属无子串冲突：`code-review-100` 归属 `code-review`、`code-fix-100` 归属 `code-fix`，互不错配；Dashboard 时间线显示 `code-fix` agent 类型而非泛型。

### 模型链
- 模型分配解析链依次为：`agents.models.code-fix` → `agents.models.code-review` → `agents.models.self-review` → `agents.models.administrator` → 默认网关；链上首个命中项决定 provider（baseurl/apikey/env）与 model，按既有 `_get_agent_model_assignment` + `_ensure_agent_config_dir` 形态注入子进程环境。
- 未登记 `agents.models.code-fix` 时回退 `agents.models.code-review`（与 code-review 完全相同的 llm 配置），不得直接跳到默认网关而无回退。
- 显式配置 `agents.models.code-fix` 时独立生效，不被 code-review 的配置覆盖。

### 写权限与产物契约
- 派发经 `worktree_manager.create(spec_name="code-review-fix", agent_type="code-fix")` 创建独立 worktree，agent 工作目录为该 worktree，不得为主树；运行中主树工作区保持不变。
- 每处置完一条问题，向框架注入的 out 文件（绝对路径，`<worktree>/.fenix/code-review/fix-out-<run_id>.jsonl`）追加一行，字段至少含 `item_id`、`status`（`fixed` | `skipped`）、`file`；定向轮修测试的条目额外带 `"fix_scope": "test"`；逐条增量落盘，不等全批处置完。
- 写入卫生三条（narrow-review-fix-loop，`agents/code-fix.md`「写入卫生」段载明，是「仅处理清单内条目、不得顺手重构清单外代码」禁令的量化补充；机械扫描留痕见 [code-fix-lane](code-fix-lane.md) 修复写入卫生核查）：
  1. 默认不新增注释或 docstring 行；例外仅两类：`[fenix-ignore:<item_id>]` 标记（忽略标记契约要求），以及修复改变了非显然行为时至多 1 行说明（且不引用任何 `item_id`）；
  2. 不新增也不改写出 `code-review item <id>`、`item <12 位十六进制>` 等台账编号注记（新增注释、既有注释改写、docstring 均适用）；既有注记不顺手清理（清单外改动禁令不变）；
  3. 每条修复的产品代码改动（新增 + 删除行，测试 / 配置 / 文档不计）≤ 30 行；超出时在该条结果行 `reason` 说明为何无法更小，无说明按违反处理。

### 定向重试轮契约
- 回归失败后的定向重试 run prompt 注入上一轮失败用例的结构化明细（nodeid + 失败摘要）：agent MUST 只修与失败用例相关的问题，MUST NOT 扩面重做全批。
- 失败用例背后的原因可能是产品代码缺陷，也可能是测试本身缺陷（断言过时、替身失真、超时替身自旋类），修复对象由 agent 依据用例信息自行判定。
- 修复对象是测试本身时，该条目产物行 `status` 照常写 `fixed` 并 MUST 额外带 `"fix_scope": "test"` 字段标注；修产品代码时不带该字段。
- 修复提交到当前 worktree 的分支；merge-back 由框架完成，agent 不得执行。
- 不得修改 `.fenix/` 下的框架运行时文件或台账 `items.jsonl`（条目状态由框架在合回成功后更新）。
- 仅处理注入清单中的条目，不得顺手重构清单外代码。
- 产物缺失判失败：退出码 0 但 out 文件不存在或零有效行时，该批判失败（不合回、不置条目 `resolved`），不得把空跑当成功。

### LLM 拒绝出口（skip_reason）
- 产物行 `status=skipped` 时 `skip_reason` 决定条目去向：`false_positive` / `not_worth_fixing` 命中拒绝白名单 → 框架 `mark_ignored` 置台账终态 `ignored`（不再跨链重修，留痕字段见 [code-review-items](../code-review-lane/code-review-items.md)）；`unfixable` / `needs_human` / 无标注 → 维持 `open` 链内跳过、跨链可重试。缺省保守：必须显式声明「误报/不值得修」才走硬出口，防 LLM 轻率清账。
- 白名单命中判定带前缀归一（整串相等快路径 + strip 后以枚举值开头）：解释文本并入 `skip_reason` 的过渡形态仍可命中硬出口，但提示词契约 MUST 写裸枚举、解释一律写 `reason` 字段。
- 同条目跨轮「首轮 skipped、重试轮 fixed」以 `fixed` 为准（纯函数分区并集口径）。
- 全批降级（整批 skipped）批无代码改动，按完成收尾继续推进下一批（consumed 语义，非 halt 非整批失败）。

## 溯源

- 2026-09-26 2026-09-26-add-code-review-auto-fix（spec/archive/2026-09-26-add-code-review-auto-fix） — 新建本页：agent 类型四处注册点、模型链缺省回退 code-review、worktree 写权限与逐条 out 文件产物契约（产物缺失判失败）。
- 2026-10-03 2026-10-03-add-codefix-targeted-retry（spec/archive/2026-10-03-add-codefix-targeted-retry） — 新增定向重试轮契约段：只修失败用例相关问题禁扩面、修复对象可为产品代码或测试本身（agent 判定）、修测试产物行 fix_scope=test 标注。
- 2026-11-04 memory-distill-unspec-landed-rules（spec/knowledge/_inbox/done/memory-distill-unspec-landed-rules.md） — 新增 LLM 拒绝出口段：skip_reason 白名单（false_positive/not_worth_fixing 经 mark_ignored 置终态 ignored，unfixable/needs_human/无标注维持 open 链内跳过）、跨轮 skipped/fixed 以 fixed 为准、全批降级按完成收尾。
- 2026-12-18 narrow-review-fix-loop（spec/changes/narrow-review-fix-loop） — 「写权限与产物契约」增写入卫生三条（默认无新注释/docstring、禁台账编号注记、每条产品代码改动 ≤30 行需 reason 说明），作为清单外改动禁令的量化补充；机械扫描留痕归 code-fix-lane 页
