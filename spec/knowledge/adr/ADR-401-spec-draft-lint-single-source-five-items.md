# ADR-401：SPEC 起草声明 lint 单源五项、与晋升同源

date: 2026-12-05
status: accepted

## Context

SPEC 起草声明 lint 存在三处断点：fenix-new skill §3.3 的晋升 lint 预检是咨询性手工 `python -c` 片段——无 CLI 子命令、会被起草会话跳过（覆盖范围内的违规仍被漏过即为证明）；title 存在性 lint 私有于晋升模块（`_lint_title`），不经 `core.deliverables` 暴露，本地预检 import 不到，属真实规则覆盖缺口；机器草稿落库闸门 `evolution.lint_draft` 只覆盖晋升五项中的两项（`lint_declared` + `lint_tasks_parseable`），title/docs-impact/integration-verify 违规的机器草稿晚到晋升端才暴露，白耗一轮完整 run。两起实际晋升 lint ERROR 事故（漏中文标题、kind 非法值+漏 Docs Impact）各耗一笔人工补丁提交。

## Decision

五项起草声明 lint（Deliverables 声明、tasks 可解析、中文标题、docs-impact、integration_verify）单源装配于 `core/evolution.py draft_lint_items`，与晋升 lint 组合段同序同源、同一份实现；所有消费面（evo/code-fix 机器草稿落库闸门 `lint_draft`、code-review 草稿复核 `_lint_draft` 薄委托、人工起草 CLI `fenix_spec.py lint` 子命令）只许委托该单源，MUST NOT 自实现第二套声明解析。晋升模块私有的 title/integration_verify lint 经公开目录形态薄包装（`lint_title_dir` / `lint_integration_verify_dir`）暴露，不搬移实现、晋升端行为与豁免口径不变。前置拦截的唯一位置是起草会话自身（skill 条款 + CLI），引擎不加 add_spec 注册门——注册天然晚于起草 git 提交，注册闸门只能加速反馈、不能前置拦截。

## Consequences

新增 lint 项或修订 lint 规则只改单源一处（`draft_lint_items` 与晋升组合段），机器与人工两个消费面即时同享，不再出现「预检覆盖清单与规则本体漂移」；薄包装让晋升模块保持私有实现细节的同时可被草稿侧复用。代价：lint 规则的调用面从晋升单向变为晋升+草稿双向耦合（promotion 与 evolution 互 import），目录形态包装与 spec 名形态入口长期并存；各消费面必须遵守分层失败语义契约——落库闸门对单项 lint 异常 fail-open 跳过、CLI 以 lint-error 条目进清单提示人工复核、模块导入失败（确定性环境故障）一律显式上抛不做 fail-open。
