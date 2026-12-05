## Deliverables

```yaml
- path: core/pm_engine/promotion.py
  kind: modify
- path: core/evolution.py
  kind: modify
- path: bin/fenix_spec.py
  kind: modify
- path: skills/fenix-new/SKILL.md
  kind: modify
- path: tests/test_spec_lint_precheck.py
  kind: new
- path: docs/help/reference/04-cli.md
  kind: modify
- path: spec/knowledge/domains/self-evolution/self-evolution.md
  kind: modify
```

## 1. 单源全量 lint 入口

- [x] 1.1 core/pm_engine/promotion.py：为 title 存在性检查新增公开薄包装（如 lint_title(project_root, spec_name)），内部复用既有 _lint_title（promotion.py:464-516）实现、fail-closed 口径与 fix-cr- 豁免，行为不变，使 deliverables/evolution 侧可 import（现状私有导致本地预检无法覆盖 title，即 case1 漏检的结构性根因）。
- [x] 1.2 core/evolution.py：lint_draft（:1698）从覆盖 lint_declared+lint_tasks_parseable 两项扩至五项单源——补 lint_docs_impact、1.1 公开的 title 检查、integration_verify；保持既有 fail-open 单项跳过口径（lint 函数自身异常记 WARNING 跳过）与 List[str] 返回契约不变。

## 2. CLI 预检子命令

- [x] 2.1 bin/fenix_spec.py：新增 lint 子命令，对指定 spec/changes/<name> 目录执行 1.2 单源全量 lint；沿用 bin/ argparse+JSON+FRAMEWORK_ROOT 惯例，JSON 输出违规清单、有违规退出码 1、零违规退出码 0，供 fenix-new skill §3.3 与人工起草收尾提交前调用。

## 3. skill 预检条款机械化

- [x] 3.1 skills/fenix-new/SKILL.md §3.3（L389-405）：预检片段改为调用 2.1 的 lint 子命令（一条命令替代手拼 python -c），条款注明覆盖五项（含 title 与 integration-verify），保留「改完重跑直到 OK、禁止带违规进入注册」纪律；注明主树为仓库内交付面、安装副本经既有 self_update_apply 同步面下发。

## 4. 测试

- [x] 4.1 tests/test_spec_lint_precheck.py：覆盖①kind 非法值（modified）草稿被 lint_draft 与 CLI 同时拦下；②缺 title 草稿被 1.1 公开包装与 CLI 拦下（case1 回归）；③缺 Docs Impact 段被拦下（case2 回归）；④零违规目录 CLI 退出码 0 且 JSON 违规清单为空；⑤既有合法草稿经扩展后 lint_draft 不误报（回归，参照 tests/test_deliverable_lint.py 惯例）。

## 5. 文档同步

- [x] 5.1 docs/help/reference/04-cli.md：fenix_spec.py 条目子命令清单「new change/status/instructions」补 lint 子命令（草稿目录全量晋升 lint 预检，JSON 输出、有违规退出码 1）
- [x] 5.2 spec/knowledge/domains/self-evolution/self-evolution.md：「草稿与同源 lint」条目的预检覆盖清单从「lint_declared + lint_tasks_parseable」两项更新为五项单源（kind 声明、任务可解析、title、docs-impact、integration-verify）