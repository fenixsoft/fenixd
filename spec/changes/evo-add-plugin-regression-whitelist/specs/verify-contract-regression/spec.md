# 能力：verify-contract-regression —— 会话插件回归白名单覆盖

## 规则

1. .fenix/verify.yaml prepare 段装配的每一个包，必须在 regression.cmd 有对应 install+test 条目；regression.cmd 段头须保留收编一致性注记。
2. fenix-dsh-session-advanced-search 与 fenix-dsh-session-grouper 两插件须同时在 prepare（install+build）与 regression（install+test）注册。
3. 回归命令形态沿用同文件先例：pnpm --dir <pkg> install --frozen-lockfile --prefer-offline，test 走各插件 package.json 的 vitest run。
4. 检查器对该项目的 regression_coverage_gap 不再产出（prepare∩¬regression 为空）。

## 验收

- verify_contract 检查器对本项目不再发 regression_coverage_gap WARNING。
- .fenix/regression/last-run.json 的 cmd 与 total 覆盖两插件套件（由验证链后续轮次产出，非实现者交付物）。
- 现有 230 项回归（cc-import+bridge）不受影响。