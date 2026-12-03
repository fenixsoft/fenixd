# Design — docs-impact-declaration

## Context

五层文档同步机制的触发层：立项即声明文档影响面，晋升时机械校验。声明块随 proposal.md 走（第一 artifact，先于 tasks 成文），机械核挂晋升 lint 链。相关实况：晋升 lint 链在 `core/pm_engine/promotion.py` `promote_drafted` 第 3 步（:250-252 三项 lint：`_lint_deliverable_declarations`/`_lint_tasks_parseable`/`_lint_title`），公共执行器 `_lint`（:381，fail-open，fn_name 在 `core.deliverables` 模块上延迟解析）；模板源 `schemas/spec-driven/templates/proposal.md`（24 行四段：Why/What Changes/Capabilities/Impact），经 `core/spec_gen.py` instructions 通道下发；`core/deliverables.py` 对 proposal.md 有叙事解析例外（:34-35「仅交付/新增语境归 deliverables，叙述性段落归 references」）。

## Goals / Non-Goals

- Goals：声明块格式契约；机械校验（结构+路径存在性）；晋升链拦截；存量豁免；模板骨架供给；映射表知识页。
- Non-Goals：声明质量的判断（映射是否找全）归评审门（docs-sync-gates SPEC，不在本机制）；docs-claims 语义断言（另一 SPEC）；docs_lint 结构检查（expand-help-docs-coverage-ux 已交付）；实现期文档任务是否完成（Deliverables 硬门+tasks 完成门已覆盖，不重复建设）。

## Decisions

### D1 声明块形态：proposal.md 尾部 `## Docs Impact` + fenced yaml

块结构：

```
## Docs Impact

​```yaml
impacted_docs: []        # 受影响的 docs/help/ 相对路径（如 guides/07-governance-safeguards.md）
knowledge_pages: []      # 受影响的 spec/knowledge/ 相对路径
no_impact: <理由>        # 与前两项至少一项并存；两者皆空时必须给出非空理由
​```
```

- 字段语义：`impacted_docs`/`knowledge_pages` 为路径数组（可空）；`no_impact` 为非空理由字符串。合法形态 = 三者至少一项实质内容：两项路径数组非空，或 `no_impact` 非空。
- Alternatives：**声明进 tasks.md Deliverables**——弃，Deliverables 是实现产物语义（new/modify/delete），docs-impact 是影响面语义（含「声明了必须改」的义务锚定），且 proposal 先于 tasks 存在，声明前置才能驱动 tasks 拆分文档任务；**独立 artifact（schema.yaml 增条目）**——弃，块是 proposal 的组成部分而非独立文档，避免 status/isComplete/applyRequires 语义膨胀；**只改 SKILL.md 章程不加机械核**——弃，无机械核即靠自觉，与机制化目标相悖。

### D2 机械校验点：晋升 lint 链第四项，复用 `_lint` fail-open 执行器

- `core/deliverables.py` 新增 `lint_docs_impact(spec_dir, project_root) -> list[str]`（签名 MUST 对齐 `_lint` 执行器对 fn 的实际调用形态 `getattr(deliverables, fn_name)(spec_dir, project_root)`，promotion.py:394，与 `lint_declared`/`lint_tasks_parseable` 同族 `(spec_dir, project_root)`；评审修正：原稿误写 `(project_root, spec_name)`，照此实现执行器会把 spec_dir/project_root 错位传入，撞上任务 1.3 ②「无 proposal.md 放行」致门静默空转），内部经 `extract_docs_impact(proposal_text)` 提取。
- `promotion.py` 第 3 步并列第四项 `_lint_docs_impact`，违规消息前缀 `docs-impact 声明 lint 未通过：`，拼接段沿用 :265-293 既有违规汇聚模式。
- **措辞纪律**：本文件 lint 消息前缀是 EventBus 唤醒匹配的字面量敏感面（:10-17 TASKS_LINT_MSG_PREFIX 注释警示的同类风险）——新前缀为独立字面量，不与 tasks 前缀共用拼接，注释显式登记「全库唯一生成点」。
- 校验基准 = 主树（proposal 阶段无实现分支）；fail-open 语义沿用执行器（lint 自身异常非阻塞放行 + WARNING 留痕）；块缺失/结构非法是确定性判定而非故障，照样违规。

### D3 存量豁免：注册日期截止常量（零豁免棘轮）

- `core/deliverables.py` 模块级常量 `DOCS_IMPACT_CUTOFF: date`，设定为本 SPEC 合并当日（实现任务落值）；`lint_docs_impact` 读 `.spec.yaml` 的 `created`，早于截止 → 直接返回空。
- 理由：截止前注册的 SPEC（含三个在飞文档 SPEC）proposal 已定稿且部分过审，追溯补块无信息增量；截止式豁免自到期（豁免面随存量 SPEC 消化自然清零），无持久豁免清单可腐化。对齐 time-semantics 域「零豁免棘轮 + 已知红基线临时登记」哲学。
- `.spec.yaml` 缺 `created` 或不可解析 → 按未豁免处理（fail-closed，与 `_lint_title` 的机械网取 fail-closed 取向一致）。

### D4 模板协同：模板骨架 + lint 双落（对 platform-port 先例的显式偏离）

platform-port-observability-checklist 刻意不落模板与 spec_gen（其约束为判断型、无机械核，生效依赖起草检查单与评审门）。本机制有机械核（块存在+路径存在），故模板与 lint 双落：模板给形状（起草者填空即合规），lint 给牙齿（不填即拦截）。模板骨架随 `instructions proposal` 通道自然下发到每次起草，`core/spec_gen.py` 生成逻辑零改动（模板文件内容即下发体）。

### D5 声明块与 Deliverables 提取器的隔离守卫

`core/deliverables.py` 对 proposal.md 的叙事解析（:34-35、:393、:440-441 doc_kind="proposal"）可能把块内路径行误判。守卫测试钉住行为：docs-impact 块的解析结果不得进入 deliverables 硬组（`new`/`modify`/`delete`）；落入 references 软组可接受（缺失仅审计留痕，无害）。若实现中发现硬组泄漏，须在提取器加 fence 跳过，不得靠放宽测试。

### D6 映射表纯参考：lint 不消费 docs-map

`docs-map.md`（能力域→帮助文档篇目映射）是起草者的查表依据，机器不消费：映射完整性是判断题归评审门；lint 只做存在性（声明的路径在主树真实存在），避免把映射表变成需要机械同步的第二真相源。

### D7 校验范围以 `docs/help/` 与 `spec/knowledge/` 为界

`impacted_docs` 路径必须落在 `docs/help/` 下（P1 合并后含组目录前缀），`knowledge_pages` 必须落在 `spec/knowledge/` 下；越界路径判违规（防声明块变成任意文件存在性检查器）。路径不存在 → 违规并列出路径（起草期常见笔误的确定性拦截）。

### D8 程序化生成通道：生成端补静态 no_impact 块（不做前缀豁免）

存在两条不经 `schemas/spec-driven/templates/proposal.md` 的程序化 proposal 生成通道，模板为 Python 内硬编码四段（实测均无 Docs Impact 块）：`core/code_review.py` `_proposal_md`（约 :3059，审查发现机械生成 `fix-cr-<slug>` SPEC）与 `core/pm_engine/family.py` `_do_legacy_fix_spec_bug_found`（约 :229，验证失败生成 `fix-{parent}`/`fix-fix-*` SPEC）。两者流经 promote_drafted（先例：promotion.py:435-437 title 门正是为此豁免 `fix-cr-`）。截止常量落值后若无处置，两条自动修复链生成的每个 SPEC 都会被本门拦下，陷入 30 分钟晋升重试循环直至人工补块。

处置：**生成端补块**——两个模板各内置一个静态 `## Docs Impact` 块，`impacted_docs`/`knowledge_pages` 空数组 + 非空 `no_impact` 常量理由（「程序化生成 SPEC，无起草者判断影响面，文档同步由 docs-sync-gates 收尾自检兜底」）。机械 SPEC 由此显式落字、满足「不允许缺块」义务，门的语义无缺口；真实影响面由五层机制的闸门层（docs-sync-gates 收尾自检）覆盖。

Alternatives（弃）：**名称前缀豁免**（对齐 title 门 `fix-cr-` 先例）——`fix-cr-` 精确豁免遗漏 family 通道；`fix-` 泛前缀豁免扩大绕门面（任意手工 SPEC 以 fix- 开头即可跳门），与 title 门「不豁免 `fix-*` 泛前缀」的保守立场相悖；且新程序化通道出现时须逐个登记豁免。生成端补块一次到位，后续新通道抄模板即合规。

## Risks / Trade-offs

- [晋升链新增 lint 增加起草摩擦] → 模板骨架使合规成本≈填空；`no_impact` 给纯代码/纯机制类 SPEC 一行逃生口。
- [截止常量是硬编码日期] → 一次性棘轮豁免，到期后无人再需要理解它；注释登记设定缘由。
- [声明质量（找没找全）无法机械判定] → 本机制只解决「声明存在+路径真实」，质量面由 docs-sync-gates 评审门接管，两层职责不重叠。

## Migration Plan

1. 落 `extract_docs_impact`/`lint_docs_impact` + 测试（纯增量，无行为变化）。
2. 晋升链挂第四项 lint + 截止常量落值（合并日）+ D8 两处程序化模板补块同批落——存量 SPEC 全豁免、新生成 fix SPEC 自带合规块，无「门已上线而生成端未补」的窗口期，线上零感知。
3. 模板骨架 + docs-map 知识页——此后新起草的 SPEC 自然带块。

## Open Questions

- 无。
