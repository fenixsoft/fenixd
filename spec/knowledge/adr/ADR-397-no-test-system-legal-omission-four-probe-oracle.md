# ADR-397：无测试体系是合法项目形态——四探针单源判定、regression 消费组件统一合法省略

date: 2026-12-05
status: accepted

## Context

verify.yaml 的 regression 段缺省在框架内曾被三种组件各自解读：code-fix 派批守卫 fail-closed 写 verify_regression_missing 信号并置 blocked（30 分钟 poll 每轮重发）；dashboard autodraft 探明无测试体系后按 no_test_system marker 结案；周期回归 INFO 跳过。同一情形三种口径，最严的一种持续烧钱：fenixd-website（无测试体系项目）2026-11-27 四轮 poll 各发一次信号、各唤起一个 Administrator 处置 run（合计 6.33 美元 / 133 turns，结论全部是「项目无测试体系、regression 段合法省略」），admin 只能项目级停用车道止损，重开即复发。LLM 处置 run 反复裁决同一确定性事实，是判据缺位而非判断问题。

## Decision

1. 无测试体系是项目的合法形态：verify.yaml 省略 regression 段对该形态构成合法省略，不是缺陷。任何消费 regression 契约的车道组件遇「契约有效但仅缺 regression 段」时 MUST 先判形态再分流——无测试体系按合法省略结案/跳过（不写升级信号、不置 blocked、不拒绝服务），有测试体系而漏配才属缺陷态走 fail-closed 信号。
2. 「无测试体系」的判定以确定性四探针为单源口径：package.json 含非空 scripts.test；pyproject.toml 含 pytest 痕迹（[tool.pytest.ini_options] 或依赖/配置）或根目录任一 requirements*.txt 含 pytest 痕迹；go.mod 存在；pom.xml 存在。缺文件/缺键/解析失败一律判否（要求正向证据，宁可维持 fail-closed 也不误豁免）。探针文件清单与 dashboard autodraft 识别清单同源对齐；新组件不得自造第二套探测，覆盖新生态时扩同一清单。
3. 豁免的执行形态是守卫分支内结案态提前退出（progress：running=False、phase=idle、reason 携带原因码、current 携带人类可读说明），MUST NOT 以 None 契约透传进执行层（批回归原语以 RegressionSpec 为必需入参，None 不可运行）。

## Consequences

- 三组件（派批守卫/autodraft/周期回归）对无测试体系同语义收敛，无测试体系项目零信号、零告警、零处置 run；修复车道静默不派批属设计内终态，经 progress reason 可巡查，项目补建测试体系并声明 regression 段后自动恢复。
- 误豁免的代价被结构限定：测试体系以未识别形态声明（如仅 Makefile/CI 跑测试）的项目车道不派批（条目停留 open），不产生无回归验证的合回；探针要求正向证据使假阴性方向（有测试体系判成无）需要项目同时不存在全部五类痕迹，概率极低。
- 确定性事实与 LLM 判断解耦：形态判定由探针裁决，Administrator 处置预算只花在真歧义上。
