# 设计：修复车道无测试体系豁免口

## 关键决策

- D1 确定性四探针（非提示词判定）：helper 探测 <root>/package.json 的 scripts.test、<root>/pyproject.toml 的 pytest 依赖/配置痕迹、<root>/go.mod、<root>/pom.xml——逐项对齐 regression_routes.py:365-369 autodraft 探测清单；要求正向证据，缺文件/缺键即判否。落点建议 core/code_fix.py 内新增模块级 helper（守卫分支直接调用，避免跨 dashboard 路由层 import；现无可直接复用的确定性 helper，_probe_is_file 只查文件存在）。
- D2 豁免插在守卫分支内：code_fix.py:5951 if contract.regression is None: 分支内先探测，四探针全否则走结案收尾（progress 记 reason=no_test_system + INFO 日志），任一命中则维持写信号+blocked 原路径；车道总开关优先级不变（enabled=false 时先于守卫返回，豁免口不冲突）。
- D3 结案态可见：progress 记录 no_test_system 原因供 dashboard/巡查读取，与 admin_monitor.py:5131 周期回归 INFO 跳过、regression_routes.py:353 autodraft 结案三处口径收敛为同一语义（无测试体系=regression 段合法省略，不告警不拒派）。

## 风险与对策

- 风险：测试体系以未识别方式声明（如仅 Makefile/CI 脚本跑测试）被误豁免——对策：四探针要求正向证据已覆盖主流生态；误豁免后果是「少一条人工裁决噪音」而非漏验证（周期回归对同情形本就 INFO 跳过，不创造新的静默无验证类）；需覆盖新生态时扩探针清单即可。
- 风险：豁免把「真漏配 regression 段的有测试体系项目」放过——对策：探针命中即不豁免仍走 fail-closed；假阴性方向（有测试体系判成无）需要项目同时不存在 package.json/pyproject/go.mod/pom.xml 任一痕迹，概率极低。
- 风险：与停用中的车道交互——对策：fenixd-website 车道现处 enabled=false（先于守卫返回），豁免口在其后不冲突；重开车道时豁免口生效即不再复发，人工回滚前置（补回归套件）仍可独立推进。