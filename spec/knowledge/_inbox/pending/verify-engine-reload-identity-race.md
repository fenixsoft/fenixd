# verify_engine 模块热重载并发轮双身份竞态（已修复 d5209cb5b）

## 结论

`_run_three_stage_verification_body` 入口每次验证轮 `importlib.reload` 全部 verify_engine 模块（常驻进程代码更新机制）。reload 锁（`_VERIFY_ENGINE_RELOAD_LOCK`）仅串行化 reload 与 reload，不覆盖「A 轮阶段1 加载场景 → A 轮阶段2 执行」窗口（verify-prepare/snapshot 构建期，分钟级）内的并发 B 轮 reload：A 轮持有的 TestScenario 实例成旧类对象，engine.run 规范化循环 `isinstance(s, TestScenario)` 全失配 → 全部走「跳过非场景对象」WARNING 分支 → normalized 空 → 零场景 env 假失败（报告 total=0 +「场景集为空/全部条目无法解析」，升级场景计划争议）。

实证案例：docs-sync-gates 2026-12-03T16:15:00Z，加载 16:13:31（v1 身份）与执行 16:15:00 之间被并发 add-chain-signal-buckets 轮入口 reload（16:14:19，v2 身份）插入；对照组 add-chain 自身加载在最后一次 reload 之后故正常执行。

## 修复

pipeline.py `_execute_stage2` 的 `engine.run` 传参统一归一 dict 形态（`s.to_dict() if hasattr(s,'to_dict') else s`）：dict 是跨身份稳定交换形态，引擎对 dict 有设计内完备解析路径（from_dict + 验收错误通道），from_dict 在 reload 后类内构造、入口后全程同身份。提交 d5209cb5b（含 test_pm_verification 断言 dict 适配）。

## 判别要点（同型故障速查）

- 引擎日志连续 N 条「跳过非场景对象: TestScenario」+「开始验证 0 个场景」= 双身份实锤（对象类型名就是 TestScenario 却被判非场景对象，无第二解释）。
- 同刻并发另一 spec 验证轮正常执行 = 并发轮 reload 插入时序佐证；场景文件主树 load_scenarios 复现加载通过 = 排除文件缺陷。
- reload 残留面其余跨身份混用（VerifyEngine 类跨版本实例化、runner 类跨版本）接口不变即无害，属 reload 语义内常态；本修复只消灭「场景对象身份判定」这一破坏面。
- pipeline 锁注释自述「窄竞窗（概率低）」影响面被低估：加载产物跨 reload 存活时段是分钟级，并发 verify 轮常态化下非小概率。
