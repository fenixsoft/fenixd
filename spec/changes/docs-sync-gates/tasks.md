## Deliverables

```yaml
- path: skills/fenix-new/SKILL.md
  kind: modify
- path: agents/spec-review.md
  kind: modify
- path: core/agent_runner/prompt_builder.py
  kind: modify
- path: spec/knowledge/domains/spec-lifecycle/docs-impact-gates.md
  kind: new
- path: spec/knowledge/domains/spec-lifecycle/_domain.md
  kind: modify
- path: tests/test_docs_sync_prompts.py
  kind: new
```

## 1. 起草义务条目（skills/fenix-new/SKILL.md）

- [x] 1.1 §3.2 交付段强制条目族（:303-319 一带，platform-port 条目 :311 旁）新增文档影响条目：按 docs-map.md 填 `## Docs Impact` 块、无影响 `no_impact` 落字、声明非空→tasks 拆文档任务并进 Deliverables；措辞引用契约来源不复制字段清单（design D1）
- [x] 1.2 条目格式与相邻强制条目逐项对齐（编号序、句式、加粗形态）

## 2. 评审核查项（agents/spec-review.md）

- [x] 2.1 评审维度区 :52 平台移植条目后新增文档影响核查项：块存在+路径真实、声明↔tasks 一致性、截止豁免语义（created 早于 `core/deliverables.py` 的 DOCS_IMPACT_CUTOFF 零 finding）；核查项措辞与 SKILL 条目同源短语（守卫锚点共用）
- [x] 2.2 severity 处置登记：文档内可补=repairable 就地修补、机制性缺失=blocking（与 platform-port 条目处置句式一致，design D2）

## 3. 收尾条件注入（core/agent_runner/prompt_builder.py）

- [x] 3.1 收尾检查阶段段构建函数（:1403-1426 一带）加条件注入：以 `self._pm.project_root / "scripts" / "docs_lint.py"` 判在场（禁 cwd 相对判定）→追加独立自检条目（命令 `python3 scripts/docs_lint.py` + 「非零退出不得收工」强制句，对齐 :1512 `_selfcheck_section` 措辞形态；不得作为 quality-gates.json 的 gate-id，gate-id 全集保持 3 项）；缺席→零注入（prompt 逐字节不变，对齐 :1005-1030 先例）
- [x] 3.2 注入哨兵短语独立可测（守卫测试锚定该短语）；不落静态模板 agents/implementer.md（动态契约归注入，防双源漂移）

## 4. 知识页（spec/knowledge/domains/spec-lifecycle/）

- [x] 4.1 新建 `docs-impact-gates.md`：结构对齐 platform-port-observability-checklist.md（机制三闸门/判据「谁在何时被机器强制」/生效点锚点/失败模式：空壳块、声明-tasks 脱节、截止豁免误报）；遵循 docs-help 域契约（以代码为准、锚点真实、元信息头）
- [x] 4.2 `_domain.md` 能力页表登记 docs-impact-gates.md 条目

## 5. 守卫测试（tests/test_docs_sync_prompts.py）

- [x] 5.1 三锚点组断言：SKILL 条目短语 / spec-review 核查项短语 / prompt_builder 注入哨兵短语；只读文件断言字符串，不构造运行时对象（design D5）；失败消息输出期望锚点
- [x] 5.2 prompt_builder 注入行为测试：tmp 项目根构造有/无 scripts/docs_lint.py 两态，断言注入出现与零注入（逐字节对比）

## 6. 收尾自检

- [ ] 6.1 `pytest tests/test_docs_sync_prompts.py` 通过；全量 pytest 无新增失败；确认主树 `scripts/docs_lint.py` 在场（前置依赖 expand-help-docs-coverage-ux 已落地，第三闸门非空转）
- [ ] 6.2 `python3 .fenix/bin/fenix_spec.py status --change docs-sync-gates` 全 artifact done；Deliverables 逐文件对账
