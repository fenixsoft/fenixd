# SPEC 起草声明 lint 预检

<!-- knowledge: capability=spec-drafting rev=1
     sources=spec/changes/evo-add-spec-draft-lint-precheck -->

SPEC 起草收尾（git 提交、进入注册）之前的声明质量预检门：以一条命令跑与引擎晋升完全同源的五项 lint，让声明类失误（漏中文标题、kind 非法值、漏 Docs Impact 段等）在起草会话内就地暴露并修正，不带违规进入注册、不白耗晋升轮次。

## 规则

- 五项同源同口径：起草声明 lint 覆盖 ① Deliverables 声明形态与 kind 枚举（`lint_declared`）② tasks.md 可解析（`lint_tasks_parseable`）③ 中文标题存在性（title）④ Docs Impact 声明块（docs-impact）⑤ integration_verify 声明值，与引擎晋升 lint（core/pm_engine/promotion.py 的 promote_drafted 组合段）同序同源、同一份实现。单源装配为 core/evolution.py `draft_lint_items`（返回「标签→零参可调用」清单，逐项执行得违规清单）；任何消费面 MUST NOT 自实现第二套声明解析。
- title 与 integration_verify 经 promotion 模块公开目录形态薄包装（`lint_title_dir` / `lint_integration_verify_dir`）暴露——不搬移晋升端实现，行为与豁免口径不变；`fix-cr-` 精确前缀草稿目录豁免中文标题，与晋升端一致。
- 三个消费面吃同一套规则：
  - 机器草稿落库闸门：core/evolution.py `lint_draft` 对 evo/code-fix 管道生成的草稿目录按全五项 fail-closed——有任一违规，草稿在落库前被删除（不留半成品），violation 原文与 agent 原始内容摘要记入条目记录，绝不落 `spec/changes/`、绝不注册 STATE.md；`List[str]` 返回契约不变。
  - code-review 车道草稿复核：core/code_review.py `_lint_draft` 薄委托 `lint_draft`。
  - 人工起草 CLI：`bin/fenix_spec.py lint --change <name>` 对指定 `spec/changes/<name>` 目录执行五项 lint，输出 JSON violations 清单；有违规退出码 1、零违规退出码 0。
- 失败语义分层：单项 lint 函数自身异常时，落库闸门按 fail-open 记 WARNING 跳过该项、不阻塞其余项；CLI 把该项以 `lint-error` 条目进违规清单提示人工复核——不静默放行也不误拦。框架模块导入失败（安装残缺 / sys.path 错）是确定性环境故障而非 lint 抖动，一律显式上抛、不做 fail-open，防止门禁静默放行带缺陷草稿。
- CLI 边界形态：目标目录不存在按用法错误处置（ok=False + 退出码 1）；无 Deliverables 标题的存量目录返回空清单，不在 lint 职责内。
- 起草纪律（fenix-new skill §3.3）：全部 artifact done 后、注册（含 `--modify` 重置为 drafted）前 MUST 运行 `python3 .fenix/bin/fenix_spec.py lint --change <name>`；exit 1 按 violations 就地修正并重跑直到 OK，禁止带违规进入注册；violations 含 `lint-error` 条目视为该项 lint 自身故障，人工复核该单项后重跑、不算通过。命令经 `.fenix/` 部署副本调用，主树 skill 文本与 bin 脚本同为仓库内交付面，安装副本由既有 self_update_apply 同步面统一下发。
- 前置拦截的唯一位置是起草会话自身（skill 条款 + CLI 命令）：引擎不做 add_spec 注册门——注册天然晚于起草 git 提交，注册闸门只能加速反馈、不能前置拦截；引擎接触点（spec_drafted 事件）的亚秒级即时 lint 与 30 分钟周期扫描兜底维持不变，晋升链路行为零变化。

## 代码锚点

- lint 单源装配与落库闸门：core/evolution.py（`draft_lint_items` / `lint_draft`）
- promotion 公开包装：core/pm_engine/promotion.py（`lint_title_dir` / `lint_integration_verify_dir` / `lint_title`）
- CLI 入口：bin/fenix_spec.py（lint 子命令）
- 消费方：core/code_review.py（`_lint_draft` 薄委托）、skills/fenix-new/SKILL.md（§3.3 预检条款）
- 守卫测试：tests/test_spec_lint_precheck.py

## 溯源

- 2026-12-05 evo-add-spec-draft-lint-precheck（spec/changes/evo-add-spec-draft-lint-precheck/） — 新增起草声明 lint 预检能力：五项单源装配（draft_lint_items）、机器草稿落库闸门由 `lint_declared`+`lint_tasks_parseable` 两项扩至全五项、promotion 公开目录形态薄包装（`lint_title_dir`/`lint_integration_verify_dir`）与 `lint_title`、fenix_spec.py 新增 lint 子命令、fenix-new skill §3.3 改为一条命令预检
