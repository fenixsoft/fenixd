# SPEC 起草声明 lint 预检强制门

## 背景与问题

2026-12-04 16:43 至 12-05 01:38 约 8.8 小时内，fenix-sdlc-evolution 项目两个新 SPEC 起草先后触发引擎 Promotion lint ERROR：build-ablation-eval-harness 漏中文标题（fenix-harness.log:53/59，两条 ERROR），add-evaluation-regression-suite 三个交付物声明 kind 写成非法值 modified 且漏 Docs Impact 段（fenix-harness.log:1017/1021/1034，三条 ERROR）。两例各耗 1 笔人工补丁提交（fc98d9db542 补 1 行 title；b0f5f0690cd 三处 kind 修正加补 Docs Impact 段），晋升分别延迟 4 分 12 秒与 10 分 51 秒。

回源核查确认缺口实态为三层：

1. **机械性缺口**：fenix-new skill §3.3「晋升 lint 预检」（SKILL.md L389-405，2026-09-06 由 add-spec-scheduling-controls 引入，事发前 7 小时刚补入 lint_docs_impact）是咨询性手工 python -c 片段，无 CLI 子命令、登记动作（state_machine.add_spec）不过 lint——case2（kind+Docs Impact，恰在 §3.3 覆盖范围内）仍被漏过，证明会被跳过或无视。
2. **覆盖缺口**：title 存在性 lint 私有于 core/pm_engine/promotion.py:464-516（_lint_title），不经 core.deliverables 暴露，本地预检片段 import 不到——case1（漏 title）照 §3.3 跑也拦不住，属真实规则覆盖缺口。
3. **复用入口不完整**：evolution.lint_draft（core/evolution.py:1698，evo/code-fix 两条机器草稿管道的落库 fail-closed 闸门）仅覆盖晋升五项 lint 中的 2 项（lint_declared+lint_tasks_parseable），title/docs-impact/integration-verify 违规的机器生成草稿要晚到晋升端才暴露，白跑一轮。

## 目标

起草收尾（git 提交前）即可用一条命令跑与引擎晋升同源的全量 lint；机器生成草稿的落库闸门覆盖全五项；fenix-new skill §3.3 预检条款指向该命令并保留「改完重跑直到 OK、禁止带违规进入注册」纪律。0 违规才允许起草收尾提交。

## Non-Goal

- 不改晋升 lint 五项规则本体：规则供给方（在途 SPEC docs-impact-declaration、既有 core/deliverables.py 实现）不动，晋升链路行为零变化。
- 不做 add_spec 注册门：引擎接触点（spec_drafted 事件）已亚秒级即时 lint（promotion.py:65 组合五项，30 分钟周期扫描仅是修复后重试兜底），且注册天然晚于起草 git 提交——注册闸门只能加速反馈、不能前置拦截，前置拦截的唯一位置是起草会话自身（skill 条款 + CLI 命令）。
- 不引入 admin 派单 checklist：引擎不派发新 SPEC 起草单（admin_auto_exec/admin_choice_exec 无起草提示词，admin 车道只起草 verify.yaml 契约且有 bin/fenix_verify_contract.py 自证先例），交互面唯一插入点是 fenix-new skill。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/reference/04-cli.md
knowledge_pages:
  - spec/knowledge/domains/self-evolution/self-evolution.md
no_impact: null
```

- docs/help/reference/04-cli.md：fenix_spec.py 条目（04-cli.md:66）子命令清单需补 lint 子命令。
- spec/knowledge/domains/self-evolution/self-evolution.md：「草稿与同源 lint」条目（self-evolution.md:20）预检覆盖清单需从「lint_declared + lint_tasks_parseable」两项更新为五项单源。