# 设计：修复车道无测试体系豁免口

## 关键决策

- D1 确定性四探针（非提示词判定）：helper 探测 <root>/package.json 的 scripts.test、<root>/pyproject.toml **或 <root>/requirements*.txt** 的 pytest 依赖/配置痕迹、<root>/go.mod、<root>/pom.xml——文件清单对齐 regression_routes.py:367 autodraft 清单（autodraft 同列 requirements*.txt）。判定口径：package.json 须 scripts.test 非空；Python 探针须 pyproject.toml（[tool.pytest.ini_options] 或依赖项）或根目录 requirements*.txt（任一文件）出现 pytest；go.mod / pom.xml 存在即命中（保守侧：宁可维持 fail-closed 信号，也不误豁免）；要求正向证据，缺文件/缺键即判否。落点建议 core/code_fix.py 内新增模块级 helper（守卫分支直接调用，避免跨 dashboard 路由层 import；现无可直接复用的确定性 helper，_probe_is_file 只查文件存在）。
- D2 豁免插在守卫分支内：code_fix.py:6031 if contract.regression is None: 分支内先探测。四探针全否时写结案态 progress（running=False、phase="idle"、reason="no_test_system"、current=人类可读说明）并 INFO 日志，然后以独立 `return {"triggered": False, "reason": "no_test_system"}` **提前退出检查点**——MUST NOT 落入后续投递路径：批 worker 的 run_regression 以 RegressionSpec 为必需入参（core/agent_runner/maintenance_runs.py:5360），regression=None 透传到执行层不可运行。任一命中则维持写信号+blocked 原路径；车道总开关优先级不变（enabled=false 时先于守卫返回，豁免口不冲突）。
- D3 结案态可见：progress 记录 no_test_system 原因供 API/巡查读取，与 admin_monitor.py:5434 周期回归 INFO 跳过、regression_routes.py:353 autodraft 结案三处口径收敛为同一语义（无测试体系=regression 段合法省略，不告警不拒派）。dashboard 进度卡仅在 phase=blocked 时渲染 reason 行（CodeFixProgressCard.tsx:459），故人类可读结案说明 MUST 写入 current 字段，reason 原码供数据面消费。

## 风险与对策

- 风险：测试体系以未识别方式声明（如仅 Makefile/CI 脚本跑测试）被误豁免——对策：四探针要求正向证据且 Python 探针同时覆盖 pyproject.toml 与 requirements*.txt（autodraft 同口径）；误豁免后果是该项目修复车道静默不派批（条目停留 open，progress reason=no_test_system 可巡查），不会产生无回归验证的合回；需覆盖新生态时扩探针清单即可。
- 风险：豁免把「真漏配 regression 段的有测试体系项目」放过——对策：探针命中即不豁免仍走 fail-closed；假阴性方向（有测试体系判成无）需要项目同时不存在 package.json scripts.test / pyproject.toml / requirements*.txt / go.mod / pom.xml 任一痕迹，概率极低。
- 风险：与停用中的车道交互——对策：fenixd-website 车道现处 enabled=false（先于守卫返回），豁免口在其后不冲突；重开车道时豁免口生效即不再复发，人工回滚前置（补回归套件）仍可独立推进。