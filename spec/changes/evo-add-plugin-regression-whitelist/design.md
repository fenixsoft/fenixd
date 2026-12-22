# 设计：会话插件回归白名单覆盖

## 跨仓交付形态（对齐 2026-11-17-add-dsh-web-password-login 先例）

实现面在兄弟仓 `/root/dsh-plugins/.fenix/verify.yaml`——宿主主树直改的 gitignored 运行时文件。注意本仓（Fenix Harness）同名路径 `.fenix/verify.yaml` 是 Fenix Harness 自己的 pytest 契约（无任何 `pnpm --dir` 插件装配、regression 走 pytest），**不是**本 SPEC 对象；实现者 MUST NOT 改本仓该文件——那会把指向不存在包目录的 `pnpm --dir fenix-dsh-session-grouper` 条目注入 Fenix Harness prepare（包目录在本仓不存在，验证 prepare 必败），且 Fenix Harness 本仓 prepare∩¬regression 会反生同款 WARNING。宿主绝对路径不可进交付声明段（等同未声明，先例 tasks.md 注记口径），本仓以基线快照+补丁镜像（`spec/changes/evo-add-plugin-regression-whitelist/verify-patch/`）为落地交付物。

## 改动点（宿主：/root/dsh-plugins/.fenix/verify.yaml，评审时点现状）

1. prepare 段（现 26-51 行）：补 fenix-dsh-session-grouper 的 install+build 块（39-42 行 session-advanced-search 条目同型，置于 resume 块之后、`verify-web-bridge.sh prepare` 步骤之前），使其进入检查器观测面（现状 grouper 两段均缺席）。
2. regression.cmd 段（现 65-74 行，起草时 57-67 行；12-03 resume 插入致漂移）：补 fenix-dsh-session-advanced-search、fenix-dsh-session-grouper、fenix-dsh-session-resume 三条 install+test 条目（69-72 行 cc-import/bridge 条目同型）；各套件 outputFile 互异（`junit-advanced-search.xml` / `junit-session-grouper.xml` / `junit-session-resume.xml`，沿用 cc-import 的 `junit-cc-import.xml` 命名法），MUST NOT 复用声明为 regression.output 的 junit.xml（bridge 专用，覆写会污染回归报告门读取面）。
3. regression 段头：加收编一致性注记（承载条目建议的 checklist 防再犯项；框架侧 core/verify_contract_template.yaml【收编一致性】注记已有同口径，此处为项目侧对齐）。

resume 收编依据：2026-12-03 admin（spec=add-float-maximize-and-session-resume）把 resume 装入 prepare（现 47-50 行，`pnpm --dir fenix-dsh-session-resume install` + `run build`，属检查器识别的两装配变体形态），regression 全文无其引用——只补 11-12 缺席的两插件则落地后缺口集仍含 resume，spec.md「不再发 WARNING」验收不可达。

## 依据与风险

- 三插件 tests/ 在盘（advanced-search 10 文件、grouper 4 文件、resume 3 文件，评审实测）、package.json 均有 NO_COLOR=1 vitest run、vitest.config.ts 在位；宿主 regression 现有 230 项仅 6.78 秒量级、timeout_seconds 1800 余量巨大，三套件增量超时风险低（外推推断，未实测执行）。
- 检查器观测面=prepare∩¬regression（core/verify_contract.py:516 `_check_regression_coverage` 挂契约装载路径，:559 `load_verify_contract(project_root)` 为探针入口；只识别 `--dir <pkg> install`（含尾随 flags）与 `--dir <pkg> run build` 两装配变体），grouper 不补 prepare 则永不进观测面——prepare 补录是必须项。
- 风险：三插件若存在环境性失败（依赖安装等）会拖慢回归轮；先例包（cc-import/bridge）同为 pnpm+vitest 形态，风险面同型，失败时按验证链既有 env 阻塞通路处置。
- 风险：宿主主树直改属跨仓写，dsh-plugins 侧运行时观测面会看见该变更——先例（password-login）以 BASELINE.md 记宿主 HEAD/status 消化归属问题，本 SPEC 同型落基线任务。
