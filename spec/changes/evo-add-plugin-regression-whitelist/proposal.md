# 提案：回归白名单补收两个会话插件

## 背景与动机

2026-11-12 验证契约扩编只做了一半：.fenix/verify.yaml prepare 段装配了 fenix-dsh-session-advanced-search（39-41 行 install+build），regression.cmd 段（57-67 行）却始终只有 cc-import 与 fenix-dsh-dashboard-bridge 两包——两个会话插件（session-advanced-search、session-grouper）的 vitest 套件自扩编起零回归执行。verify_contract 检查器对 prepare 有而 regression 无的包发 regression_coverage_gap WARNING（fenixd 仓 core/verify_contract.py:510 起，只警告不阻断），该 WARNING 自 2026-11-16T17:11:45Z 首发以来留存 47 条零收敛。2026-11-30 01:18 合并的 code-fix 批次 cbdc694（6 条台账修复）再次触及 session-advanced-search/src/host/page.ts 与 session-grouper/src/host/migrator.ts，又一次零插件面回归入主树；git log 统计 11-13~11-30 触及两插件的 code-fix 提交 30+ 个。11-15 每日自省既有条目已判「值得立项·接受」但 15 天未执行，本 SPEC 是其落地载体。

## 目标

1. regression.cmd 补 fenix-dsh-session-advanced-search 与 fenix-dsh-session-grouper 的 install+vitest 回归条目（沿用同文件 --frozen-lockfile --prefer-offline 先例形态）。
2. prepare 段补 fenix-dsh-session-grouper 装配（现状 grouper 两段均缺席，检查器只比对 prepare∩¬regression，不补 prepare 则永不进观测面）。
3. regression.cmd 段头加项目侧收编一致性注记（prepare 新装配包必须同步注册 regression），对齐框架模板注记口径，防再犯。

## 非目标

- 不改框架检查器逻辑（fenixd 侧 evo-add-regression-coverage-guard 已归档交付检查器与模板指引，知识页明载项目侧缺口由项目侧执行）。
- 不做动态发现改造（先行补录止血，动态发现留待后续评估）。
- 不在本 SPEC 内执行回归轮（回归条目由框架验证链消费）。