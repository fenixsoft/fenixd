# design — SPEC 起草声明 lint 预检强制门

## 根因与决策

晋升 lint 五项由 promote_drafted（core/pm_engine/promotion.py:65，组合段 L257-266，违规 ERROR 输出 L320-323）组合：deliverables 声明（_lint_deliverable_declarations:432 → core/deliverables.lint_declared:2960）、tasks 可解析（:437 → lint_tasks_parseable:3564）、title 存在性（_lint_title:464-516，模块私有、fail-closed、fix-cr- 前缀豁免）、docs-impact（:444 → lint_docs_impact:3751）、integration-verify（:519 → core.integration_verify）。

决策一：单源入口落在 evolution.lint_draft（core/evolution.py:1698-1746）。它已是 evo/code-fix 两条机器草稿管道的落库闸门（违规删草稿 fail-closed 先例 evolution.py:1999），扩至五项后机器草稿与人工起草 CLI 两个消费面同吃一套规则；title 经 promotion 模块新增公开薄包装 lint_title 暴露（内部复用 _lint_title，行为与豁免口径不变）。

决策二：CLI 挂 bin/fenix_spec.py 新增 lint 子命令，而非独立 bin 脚本。fenix_spec.py 已是 fenix-new skill 的既定入口（argparse+JSON 输出、FRAMEWORK_ROOT sys.path 注入、经 .fenix/bin 软链接调用），lint 子命令复用同壳：输出 violations JSON，有违规退出码 1、零违规退出码 0。

决策三：skill §3.3（L389-405）改写为调用 fenix_spec.py lint（一条命令替代手拼 python -c），条款注明覆盖五项（含 title 与 integration-verify），保留「改完重跑直到 OK、禁止带违规进入注册」纪律；§5 提交段既有 title 完整性补写检查（L445）保留不动。主树为唯一仓库内交付面，安装副本经既有 self_update_apply 同步面（self_update_apply.py:114 已列 skills/fenix-new/SKILL.md）下发，不在本 SPEC 内手工同步。

## 失败模式与回退

- lint 函数自身异常沿用既有 fail-open 口径（evolution.py:1729 先例）：单项 lint 抛异常记 WARNING 跳过该项、不阻塞其余项；CLI 场景下该项以 lint-error 条目进违规清单提示人工复核，不静默放行也不误拦。
- promotion.py 新增公开包装不改 _lint_title 行为，晋升链路零变化（tests 回归固化）。
- CLI 对不存在/无声明段的 spec 目录按既有 lint 语义返回违规清单（无 Deliverables 标题的存量目录返回空清单不在 lint 职责内）。