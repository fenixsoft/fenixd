# Design

## 检查点位置

- core/pm_engine/family.py 升级闸门冻结分支（fail_rounds≥3 判定后的落地段）：插在 _prewrite_guard 三查（脏值/已冻结/状态漂移，family.py:465-530）通过之后、写 frozen 之前。
- 在飞数据源：worktree_manager 活跃 worktree 判定 + liveness 子进程树（按 worktree 路径/提示词路径判活）；不使用 active_runs 计数（daemon 实测计数不可信，须看子进程树）。
- 双车道覆盖：12-03 例中 impl run 是 pm_engine bug-found 打回链自派（非 fastlane 派发），快车道同刻也在同 spec 持锁——impl 车道与 code-fix（fastlane）车道任一在飞即顺延，缺一不可。

## 顺延语义

- 在飞 → 本扫描周期不落地冻结，日志留痕「升级冻结顺延：在飞修复 run <run_id> 等待终态」，spec 级顺延计数 +1（如 _escalation_freeze_deferred_rounds），告警面板可观测。
- 连续顺延 ≥2 个扫描周期 → 照常落地冻结，error 追加「在飞修复等待超限（顺延 N 轮）」。
- 在飞 run 终态后：失败/超时 → 下一周期照常冻结；成功 → 验证结果刷新失败面，闸门按新结果自然消解，无需冻结。
- 形态对齐既有 PREFLIGHT_DEFERRED infra 顺延（不计连败、留痕、周期重判）。

## 方案取舍

- 主案取「扫描周期顺延」：实现面窄（family.py 单点分支）、升级时效损失有界（最晚 2 个扫描周期）、不引入新记账体系。
- 不取「受理登记至终态全程挂起计数」：需跨 judge/engine/family 三处接线，影响面大；顺延方案已达成同等保护。

## 边界

- 冻结最晚延迟 2 个扫描周期落地；顺延期间升级告警照常呈现（面板可见「冻结顺延」状态）。
- 顺延期间若该 spec 产生新验证失败轮次，照常计入 fail_history，不因顺延丢失升级证据。