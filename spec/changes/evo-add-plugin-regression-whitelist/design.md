# 设计：会话插件回归白名单覆盖

## 改动点（单仓：dsh-plugins）

1. .fenix/verify.yaml prepare 段：补 fenix-dsh-session-grouper 的 install+build 条目（39-41 行 session-advanced-search 条目同型），使其进入检查器观测面。
2. .fenix/verify.yaml regression.cmd 段：补两插件 install+test 条目（61-64 行 cc-import/bridge 条目同型）。
3. .fenix/verify.yaml regression 段头：加收编一致性注记（承载条目建议的 checklist 防再犯项；框架侧 verify_contract_template.yaml:39-46 已有同口径注记，此处为项目侧对齐）。

## 依据与风险

- 两插件 tests/ 在盘（advanced-search 10 文件、grouper 4 文件）、package.json 均有 NO_COLOR=1 vitest run、vitest.config.ts 在位；同文件回归预算下现有 230 项仅 6.78 秒量级，两插件增量超时风险低（外推推断，未实测执行）。
- 检查器观测面=prepare∩¬regression（core/verify_contract.py:451-480 只识别 --dir <pkg> install/build 形态），grouper 不补 prepare 则永不进观测面——prepare 补录是必须项。
- 风险：两插件若存在环境性失败（依赖安装等）会拖慢回归轮；先例包（cc-import/bridge）同为 pnpm+vitest 形态，风险面同型，失败时按验证链既有 env 阻塞通路处置。