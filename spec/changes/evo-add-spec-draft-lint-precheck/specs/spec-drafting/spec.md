# capability: spec-drafting

SPEC 起草管道的声明质量门：起草会话在 git 提交前以与引擎晋升同源的规则集自检交付声明与配套文档，违规在入库前拦截。

## 覆盖面

- 单源全量 lint：title 存在性、Deliverables 声明形态与 kind 枚举、tasks 可解析、Docs Impact 声明、integration-verify 五项，与引擎晋升 lint（core/pm_engine/promotion.py promote_drafted）同源同口径。
- 可执行入口：bin/fenix_spec.py lint 子命令，JSON 输出违规清单，有违规退出码非 0、零违规退出码 0。
- 复用闸门：core/evolution.py lint_draft 对 evo/code-fix 机器生成草稿按全五项 fail-closed（违规删草稿先例 evolution.py:1999）。
- 纪律条款：fenix-new skill §3.3 预检指向 lint 子命令，改完重跑直到 OK，禁止带违规进入注册。

## 非目标

- 不改变晋升 lint 规则本体与晋升时序（spec_drafted 即时 lint 加周期扫描兜底维持现状）。
- 不做引擎注册门（起草 git 提交早于引擎接触点，注册闸门不能前置拦截）。