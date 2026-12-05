# 能力：code-fix（无测试体系豁免口）

## 需求

### R1 无测试体系豁免
- 派批守卫在 regression is None 时 MUST 先做无测试体系探测（四探针：package.json 含非空 scripts.test；pyproject.toml 或 requirements*.txt 含 pytest 依赖/配置痕迹；go.mod 存在；pom.xml 存在；文件清单与 regression_routes.py _autodraft_prompt 同口径）；四探针全否时 MUST NOT 写 verify_regression_missing 信号、MUST NOT 置 blocked、MUST NOT 派批，MUST 以 running=False / phase="idle" / reason="no_test_system" 记 progress（current 携带人类可读说明）并 INFO 日志后提前退出检查点。

### R2 有测试体系行为不变
- 任一探针命中（项目有测试体系）而 regression 段缺失时，保持现有 fail-closed 行为：写信号、置 blocked、不派批；regression 段存在时全链路行为 MUST NOT 改变。

### R3 豁免边界
- 豁免仅在验证契约成功加载且其余必填段有效、仅 regression 为 None 时生效；verify_contract_missing 等其他 blocked 路径与车道总开关（code_fix.py:5281 enabled 守卫）行为 MUST NOT 受影响。