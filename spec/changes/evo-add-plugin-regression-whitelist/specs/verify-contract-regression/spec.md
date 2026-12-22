# 能力：verify-contract-regression —— 会话插件回归白名单覆盖

## 规则

1. dsh-plugins 契约 `.fenix/verify.yaml` prepare 段装配的每一个包，必须在 regression.cmd 有对应 install+test 条目；regression.cmd 段头须保留收编一致性注记。
2. fenix-dsh-session-advanced-search、fenix-dsh-session-grouper 与 fenix-dsh-session-resume 三插件须同时在 prepare（install+build）与 regression（install+test）注册（resume 的 prepare 已于 2026-12-03 入场，本 SPEC 只补其 regression 面）。
3. 回归命令形态沿用同文件先例：pnpm --dir <pkg> install --frozen-lockfile --prefer-offline，test 走各插件 package.json 的 vitest run；各套件 outputFile 互异（junit-<pkg 短名>.xml），MUST NOT 复用声明为 regression.output 的 junit.xml。
4. 实现面落点为兄弟仓宿主主树直改（/root/dsh-plugins/.fenix/verify.yaml，gitignored 运行时文件）；本仓（Fenix Harness）以基线快照+补丁镜像为落地交付物，MUST NOT 改本仓同名 .fenix/verify.yaml（对齐 2026-11-17-add-dsh-web-password-login 跨仓交付形态）。
5. 检查器以 /root/dsh-plugins 为项目根装载契约，对该项目的 regression_coverage_gap 不再产出（prepare∩¬regression 为空）。

## 验收

- verify_contract 检查器以 dsh-plugins 为项目根装载契约不再发 regression_coverage_gap WARNING。
- .fenix/regression/last-run.json 的 cmd 与 total 覆盖三插件套件（由 dsh-plugins 验证链后续轮次产出，非实现者交付物）。
- 现有 230 项回归（cc-import+bridge）不受影响。
- 本仓 spec/changes/evo-add-plugin-regression-whitelist/verify-patch/ 下留有宿主基线与补丁镜像。
