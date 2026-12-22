# 提案：修复车道无测试体系豁免口

## 背景

code-fix 车道派批守卫对「验证契约缺 regression 段」一律 fail-closed：core/code_fix.py:6031 对 regression is None 写 verify_regression_missing 信号并置 blocked，无任何「无测试体系」豁免口（守卫链 grep no_test_system 零命中；守卫随车道核心 1fce7d3f2 2026-09-21 落地，框架仓与项目运行副本 diff 为空）。fenix-website 项目无测试体系（.fenix/verify.yaml 第 10 行头注自述有意省略 regression 段），2026-11-27 17:08-18:37 UTC 四个 30 分钟 poll 各发一次信号、各唤起一个 Administrator 处置 run（终态 0.818446/1.977948/1.127291/2.403840 美元、19/44/25/45 turns，合计 6.33 美元 133 turns），四轮结论一致「项目无测试体系、regression 段合法省略」。admin 已于 11-28 项目级停用该车道止损（.fenix/config.yaml admin.code_review_fix.enabled=false 带日期注记），但 verify.yaml 现状未变，重开车道即复发；升级单 7eb7f1e8c368/9b0cbf8e7ebd/59a0dfb2818f/998ecf99ec7a 全部 handled=false。

同情形在框架已有两种宽松口径，唯守卫拒派最严：autodraft 官方结案（core/dashboard/routes/regression_routes.py:353「项目无可用测试体系时维持原契约不变并输出 FENIX_REGRESSION_DRAFT_RESULT: no_test_system marker 结案」，探测清单 :367：package.json scripts.test / pyproject.toml 或 requirements*.txt 的 pytest / go.mod / pom.xml）；周期回归 INFO 跳过（core/admin_monitor.py:5434「项目未配置全量回归（verify.yaml regression 段缺失），跳过周期回归」，fenix-harness.log 2026-11-27T18:02:45Z 实测在案）。此外信号在途去重门对已处置信号失效（core/code_fix.py:4082-4099 将 handled/escalated 记录排除出保护），处置一次只能压制一轮，30 分钟 poll 即合法重发。

## 目标

1. 守卫豁免：验证契约存在且其余段有效、仅 regression 为 None、且确定性四探针判明项目无测试体系时，不再写信号与 blocked、也不派批，按 no_test_system 原因结案收尾（progress 记原因 + INFO 日志，提前退出检查点）。
2. 口径对齐：探测清单与 autodraft _autodraft_prompt 一致，消除守卫/autodraft/周期回归三组件对同一情形的三种口径分裂。

## 非目标

- 不动信号在途去重门（core/code_fix.py:4082-4099）与 30 分钟 poll 节奏；有测试体系但漏配 regression 段的项目仍 fail-closed 发信号。
- 不改 autodraft 流程与 no_test_system marker 语义（regression_routes.py:332/384）。
- 不替项目补测试体系（fenix-website 车道回滚前置=先立 SPEC 补真实回归套件，属项目侧动作）。
- 不做「契约显式无回归声明」新字段形态（第 3 轮处置点名的可选替代方案，需要用户自述语义时另立）。