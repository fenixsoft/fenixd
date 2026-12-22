# 提案：回归白名单补收两个会话插件

## 背景与动机

2026-11-12 验证契约扩编只做了一半：.fenix/verify.yaml prepare 段装配了 fenix-dsh-session-advanced-search（现 39-42 行 install+build），regression.cmd 段（起草时 57-67 行；2026-12-03 resume 插入后漂移至现 65-74 行）却始终只有 cc-import 与 fenix-dsh-dashboard-bridge 两包——两个会话插件（session-advanced-search、session-grouper）的 vitest 套件自扩编起零回归执行。verify_contract 检查器对 prepare 有而 regression 无的包发 regression_coverage_gap WARNING（Fenix Harness 仓 core/verify_contract.py:510 起，只警告不阻断），该 WARNING 自 2026-11-16T17:11:45Z 首发以来留存 47 条零收敛。2026-11-30 01:18 合并的 code-fix 批次 cbdc694（6 条台账修复）再次触及 session-advanced-search/src/host/page.ts 与 session-grouper/src/host/migrator.ts，又一次零插件面回归入主树；git log 统计 11-13~11-30 触及两插件的 code-fix 提交 30+ 个。11-15 每日自省既有条目已判「值得立项·接受」但 15 天未执行，本 SPEC 是其落地载体。

评审时点勘误与落点声明（2026-12-05 spec-review 就地修补）：①2026-12-03 admin（spec=add-float-maximize-and-session-resume env 阻塞）已把 fenix-dsh-session-resume 装入 prepare（现 47-50 行 install+build）而 regression 仍无其引用——当前「只装不测」缺口集不止两插件，本 SPEC 一并收编 resume，否则检查器 WARNING 清零目标不可达。②本 SPEC 实现面落点为兄弟仓 `/root/dsh-plugins/.fenix/verify.yaml`（宿主主树直改的 gitignored 运行时文件）；本仓（Fenix Harness）同名路径 `.fenix/verify.yaml` 是 Fenix Harness 自己的 pytest 契约（regression 走 pytest、无任何 `pnpm --dir` 插件装配），绝非本 SPEC 对象，MUST NOT 改。跨仓交付形态对齐本仓已归档先例 2026-11-17-add-dsh-web-password-login：宿主绝对路径不进交付声明段，本仓以基线快照+补丁镜像（verify-patch/）为落地交付物。

## 目标

1. regression.cmd 补 fenix-dsh-session-advanced-search、fenix-dsh-session-grouper 与 fenix-dsh-session-resume 的 install+vitest 回归条目（沿用同文件 --frozen-lockfile --prefer-offline 先例形态；resume 系 2026-12-03 后扩入的缺口，与前两插件一并清零，各套件 outputFile 互异）。
2. prepare 段补 fenix-dsh-session-grouper 装配（现状 grouper 两段均缺席，检查器只比对 prepare∩¬regression，不补 prepare 则永不进观测面）。
3. regression.cmd 段头加项目侧收编一致性注记（prepare 新装配包必须同步注册 regression），对齐框架模板注记口径，防再犯。

## 非目标

- 不改框架检查器逻辑（Fenix Harness 侧 evo-add-regression-coverage-guard 已归档交付检查器与模板指引，知识页明载项目侧缺口由项目侧执行）。
- 不做动态发现改造（先行补录止血，动态发现留待后续评估）。
- 不在本 SPEC 内执行回归轮（回归条目由 dsh-plugins 侧验证链车道消费）。