## Deliverables

```yaml
- path: core/deliverables.py
  kind: modify
- path: core/pm_engine/promotion.py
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

- [ ] 1.1 新增 `extract_docs_impact(proposal_text: str) -> dict | None`：定位 `## Docs Impact` 段内首个 fenced yaml 块并解析；返回 `{"impacted_docs": [...], "knowledge_pages": [...], "no_impact": str}`（缺段/缺块/不可解析返回 None）；跳过 yaml fence 内内容时不得影响同文件其他 fenced 块的既有解析行为
- [ ] 1.2 新增模块级常量 `DOCS_IMPACT_CUTOFF`（`datetime.date` 类型，落值为本 SPEC 合并当日，注释登记设定缘由与棘轮豁免语义）
- [ ] 1.3 新增 `lint_docs_impact(project_root, spec_name) -> list[str]`（签名与返回形态对齐 `lint_declared`/`lint_tasks_parseable` 同族，供 promotion.py `_lint` 执行器按 fn 名解析）：①读 `.spec.yaml` `created`，早于截止 → 返回空（豁免）；缺失/不可解析 → 按未豁免继续；②无 proposal.md → 返回空（尚未起草，非本门职责）；③提取 None → 违规「缺少 Docs Impact 声明块」附补块指引；④三字段全空且无 no_impact → 违规；⑤路径越界（不在 docs/help/ 或 spec/knowledge/ 下）或主树不存在 → 逐条违规并列路径
- [ ] 1.4 确认 Deliverables 提取器对声明块的处理：docs-impact 块内容不得进入 deliverables 硬组（`new`/`modify`/`delete`）；若既有语境判定会把块内路径落进硬组，则在提取器对 proposal.md 增加 Docs Impact fence 跳过；落入 references 软组可接受

## 2. 晋升链挂钩（core/pm_engine/promotion.py）

- [ ] 2.1 新增 `_lint_docs_impact`（对齐 `_lint_deliverable_declarations` :403-405 形态，fn 名 `lint_docs_impact`），并入 `promote_drafted` 第 3 步（:250-252 三项 lint 旁并列第四项）
- [ ] 2.2 违规汇聚：沿用 :265-293 既有模式新增独立消息段，前缀 `docs-impact 声明 lint 未通过：`；不与 Deliverables/tasks 前缀共用拼接；在该前缀旁加注释登记「全库唯一生成点、EventBus 唤醒匹配字面量敏感面」（对齐 :10-17 TASKS_LINT_MSG_PREFIX 的注释纪律）

## 3. 模板骨架（schemas/spec-driven/templates/proposal.md）

- [ ] 3.1 既有四段之后追加 `## Docs Impact` 段：fenced yaml 三字段骨架（`impacted_docs`/`knowledge_pages` 空数组 + `no_impact` 空值），每字段一行注释说明语义与「无影响也须落字」义务；骨架形态与 design D1 逐字一致
- [ ] 3.2 `python3 .fenix/bin/fenix_spec.py instructions proposal --change docs-impact-declaration` 实测下发内容含骨架（生成链路零改动验证）

## 4. 能力面映射表知识页（spec/knowledge/domains/docs-help/）

- [ ] 4.1 新建 `docs-map.md`：知识真相源 8 组能力域（spec/knowledge/index.md）→ docs/help 分组篇目（P1 分组结构：getting-started/guides/reference/runbooks + 根级 README/install）的映射表，含「起草时如何用本表填 docs-impact 块」用法段与「本表纯参考、lint 不消费、质量归评审门」边界声明；遵循 docs-help 域契约（help-docs.md：以代码为准、锚点真实存在、元信息头）
- [ ] 4.2 `_domain.md` 能力页表登记 docs-map.md 条目（简介 + 更新时间）

## 5. 测试（tests/test_docs_impact.py）

- [ ] 5.1 `extract_docs_impact` 正反例：合法三形态（清单型/无影响型/混合型）、缺段、缺块、yaml 损坏、多 fenced 块共存的定位正确性
- [ ] 5.2 `lint_docs_impact`：tmp 项目根构造 SPEC 目录——路径存在性（存在/越界/不存在）、三字段全空违规、`created` 截止豁免与缺失 fail-closed、无 proposal.md 放行
- [ ] 5.3 晋升集成：经 promotion.py `_lint` 执行器形态调用（fn 名解析路径）返回一致；违规消息前缀 `docs-impact 声明 lint 未通过：` 存在性断言
- [ ] 5.4 隔离守卫（design D5）：含声明块的 proposal.md 过 Deliverables 提取器，硬组（new/modify/delete）不含块内路径（references 软组允许）
- [ ] 5.5 模板骨架断言：`schemas/spec-driven/templates/proposal.md` 含 `## Docs Impact` 与三字段键名（字符串锚点测试）

## 6. 收尾自检

- [ ] 6.1 `pytest tests/test_docs_impact.py` 通过；全量 pytest 无新增失败
- [ ] 6.2 `python3 .fenix/bin/fenix_spec.py status --change docs-impact-declaration` 全 artifact done；Deliverables 逐文件对账（新文件在盘、修改文件 diff 与声明一致）
