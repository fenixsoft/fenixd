## Deliverables

```yaml
- path: core/deliverables.py
  kind: modify
- path: core/pm_engine/promotion.py
  kind: modify
- path: core/code_review.py
  kind: modify
- path: core/pm_engine/family.py
  kind: modify
- path: schemas/spec-driven/templates/proposal.md
  kind: modify
- path: spec/knowledge/domains/docs-help/docs-map.md
  kind: new
- path: spec/knowledge/domains/docs-help/_domain.md
  kind: modify
- path: tests/test_docs_impact.py
  kind: new
```

## 1. 提取与 lint 纯函数（core/deliverables.py）

- [x] 1.1 新增 `extract_docs_impact(proposal_text: str) -> dict | None`：定位 `## Docs Impact` 段内首个 fenced yaml 块并解析；返回 `{"impacted_docs": [...], "knowledge_pages": [...], "no_impact": str}`（缺段/缺块/不可解析返回 None）；跳过 yaml fence 内内容时不得影响同文件其他 fenced 块的既有解析行为
- [x] 1.2 新增模块级常量 `DOCS_IMPACT_CUTOFF`（`datetime.date` 类型，落值为本 SPEC 合并当日，注释登记设定缘由与棘轮豁免语义）
- [x] 1.3 新增 `lint_docs_impact(spec_dir, project_root) -> list[str]`（签名与返回形态对齐 `lint_declared`/`lint_tasks_parseable` 同族 `(spec_dir, project_root)`——`_lint` 执行器按 `getattr(deliverables, fn_name)(spec_dir, project_root)` 调用（promotion.py:394），评审修正：原稿误写 `(project_root, spec_name)`，照此实现参数错位会撞上②致门静默空转），供 promotion.py `_lint` 执行器按 fn 名解析：①读 `<spec_dir>/.spec.yaml` `created`，早于截止 → 返回空（豁免）；缺失/不可解析 → 按未豁免继续；②无 proposal.md → 返回空（尚未起草，非本门职责）；③提取 None → 违规「缺少 Docs Impact 声明块」附补块指引；④三字段全空且无 no_impact → 违规；⑤路径越界（不在 docs/help/ 或 spec/knowledge/ 下）或主树不存在 → 逐条违规并列路径
- [x] 1.4 确认 Deliverables 提取器对声明块的处理：docs-impact 块内容不得进入 deliverables 硬组（`new`/`modify`/`delete`）；若既有语境判定会把块内路径落进硬组，则在提取器对 proposal.md 增加 Docs Impact fence 跳过；落入 references 软组可接受
- [x] 1.5 程序化生成通道补静态声明块（design D8）：`core/code_review.py` `_proposal_md`（约 :3059）与 `core/pm_engine/family.py` `_do_legacy_fix_spec_bug_found`（约 :229）的硬编码 proposal 模板各内置 `## Docs Impact` 块——`impacted_docs`/`knowledge_pages` 空数组 + 非空 `no_impact` 常量理由「程序化生成 SPEC，无起草者判断影响面，文档同步由 docs-sync-gates 收尾自检兜底」；不采用名称前缀豁免（泛前缀扩大绕门面，与 promotion.py:435-437 title 门「不豁免 fix-* 泛前缀」立场相悖）

## 2. 晋升链挂钩（core/pm_engine/promotion.py）

- [x] 2.1 新增 `_lint_docs_impact`（对齐 `_lint_deliverable_declarations` :403-405 形态，fn 名 `lint_docs_impact`），并入 `promote_drafted` 第 3 步（:250-252 三项 lint 旁并列第四项）
- [x] 2.2 违规汇聚：沿用 :265-293 既有模式新增独立消息段，前缀 `docs-impact 声明 lint 未通过：`；不与 Deliverables/tasks 前缀共用拼接；在该前缀旁加注释登记「全库唯一生成点、EventBus 唤醒匹配字面量敏感面」（对齐 :10-17 TASKS_LINT_MSG_PREFIX 的注释纪律）

## 3. 模板骨架（schemas/spec-driven/templates/proposal.md）

- [x] 3.1 既有四段之后追加 `## Docs Impact` 段：fenced yaml 三字段骨架（`impacted_docs`/`knowledge_pages` 空数组 + `no_impact` 空值），每字段一行注释说明语义与「无影响也须落字」义务；骨架形态与 design D1 逐字一致
- [x] 3.2 `python3 .fenix/bin/fenix_spec.py instructions proposal --change docs-impact-declaration` 实测下发内容含骨架（生成链路零改动验证）

## 4. 能力面映射表知识页（spec/knowledge/domains/docs-help/）

- [x] 4.1 新建 `docs-map.md`：知识真相源 8 组能力域（spec/knowledge/index.md）→ docs/help 篇目的映射表。路径形态以**实现时点主树实际结构**为准：P1（restructure-help-docs-ia，起草时未合并、主树为扁平结构 01-…16 + 根级 README）已合并则用分组路径（getting-started/guides/reference/runbooks + 根级 README/install），未合并则按扁平结构成文并在文内登记「P1 合并后随 docs-sync-gates 链对账更新」——遵守 docs-help 域契约「以代码为准、锚点真实存在」，不为未落地的目标结构预写悬空锚点。含「起草时如何用本表填 docs-impact 块」用法段与「本表纯参考、lint 不消费、质量归评审门」边界声明；遵循 docs-help 域契约（help-docs.md：以代码为准、锚点真实存在、元信息头）
- [x] 4.2 `_domain.md` 能力页表登记 docs-map.md 条目（简介 + 更新时间）

## 5. 测试（tests/test_docs_impact.py）

- [x] 5.1 `extract_docs_impact` 正反例：合法三形态（清单型/无影响型/混合型）、缺段、缺块、yaml 损坏、多 fenced 块共存的定位正确性
- [x] 5.2 `lint_docs_impact`：tmp 项目根构造 SPEC 目录——路径存在性（存在/越界/不存在）、三字段全空违规、`created` 截止豁免与缺失 fail-closed、无 proposal.md 放行
- [x] 5.3 晋升集成：经 promotion.py `_lint` 执行器形态调用（fn 名解析路径）返回一致；违规消息前缀 `docs-impact 声明 lint 未通过：` 存在性断言
- [x] 5.4 隔离守卫（design D5）：含声明块的 proposal.md 过 Deliverables 提取器，硬组（new/modify/delete）不含块内路径（references 软组允许）
- [x] 5.5 模板骨架断言：`schemas/spec-driven/templates/proposal.md` 含 `## Docs Impact` 与三字段键名（字符串锚点测试）
- [x] 5.6 程序化通道补块断言（design D8）：`_proposal_md`（code_review.py）与 family fix proposal 生成的产物文本过 `extract_docs_impact` 返回非 None、`no_impact` 非空、`lint_docs_impact` 零违规

## 6. 收尾自检

- [x] 6.1 `pytest tests/test_docs_impact.py` 通过；全量 pytest 无新增失败（有界入口实测 1008.6s：2 失败中 timelib 守卫违规系本分支引入已修复并定向回归全绿，test_daily_cap 在 base 树复现实锤存量非本分支新增；test_docs_impact 36 例通过）
- [x] 6.2 `python3 .fenix/bin/fenix_spec.py status --change docs-impact-declaration` 全 artifact done；Deliverables 逐文件对账（新文件在盘、修改文件 diff 与声明一致）
