# spec-drafting Specification

## ADDED Requirements

### Requirement: 单源全量 lint 与晋升同源同口径

SPEC 起草声明 lint SHALL 覆盖五项：title 存在性、Deliverables 声明形态与 kind 枚举、tasks 可解析、Docs Impact 声明、integration-verify，与引擎晋升 lint（core/pm_engine/promotion.py promote_drafted）同源同口径；任何单项违规 SHALL 在起草收尾（git 提交前）被拦截。

#### Scenario: 违规草稿入库前拦截

- **WHEN** 对草稿目录运行单源全量 lint 且存在任一项违规
- **THEN** lint 返回违规清单并以非零退出码报告，违规不得进入注册
- **WHEN** 草稿零违规
- **THEN** lint 通过，允许进入注册

### Requirement: 可执行 CLI 预检入口

bin/fenix_spec.py SHALL 提供 lint 子命令，对指定 spec/changes/<name> 目录执行单源全量 lint：JSON 输出违规清单，有违规退出码非 0、零违规退出码 0。

#### Scenario: CLI 预检退出码契约

- **WHEN** 运行 fenix_spec.py lint
- **THEN** 输出 JSON 违规清单；有违规时退出码 1，零违规时退出码 0

### Requirement: 机器草稿落库闸门全五项覆盖

core/evolution.py lint_draft SHALL 对 evo/code-fix 机器生成草稿按全五项 fail-closed（违规删草稿先例 evolution.py:1999），保持既有 fail-open 单项跳过口径与 List[str] 返回契约不变。

#### Scenario: 机器草稿带违规

- **WHEN** evo/code-fix 管道生成草稿且任一项 lint 违规
- **THEN** 草稿在落库前被拦下删除，违规原文记入条目记录，绝不落 spec/changes/、绝不注册 STATE.md

### Requirement: 起草纪律条款机械化

fenix-new skill §3.3 预检条款 SHALL 指向 lint 子命令，保留「改完重跑直到 OK、禁止带违规进入注册」纪律。

#### Scenario: 预检发现违规

- **WHEN** §3.3 预检返回违规
- **THEN** 起草会话按违规消息就地修正并重跑直到 OK，MUST NOT 带违规进入注册

## 非目标

- 不改变晋升 lint 规则本体与晋升时序（spec_drafted 即时 lint 加周期扫描兜底维持现状）。
- 不做引擎注册门（起草 git 提交早于引擎接触点，注册闸门不能前置拦截）。
