## REMOVED Requirements

### Requirement: 帮助文档集由 11 篇文档构成
**Reason**: 文档集已增长至 16 篇正文（07 保障、11 日志、12-16 五篇均不在该契约清单内），平铺编号契约与现实严重脱节；结构被分组 IA 取代（见本篇 ADDED「帮助文档集分组结构」）。
**Migration**: 平铺 docs/help/*.md 全部按组迁移（getting-started/guides/reference/runbooks），根级保留 README.md 与 install.md；后续一切结构契约以「帮助文档集分组结构」为准。

## ADDED Requirements

### Requirement: 帮助文档集分组结构
`docs/help/` SHALL 按读者任务分四组组织，组目录名固定为 `getting-started/`、`guides/`、`reference/`、`runbooks/`，归置映射 MUST 与下表一致：

| 组 | 文档 |
|----|------|
| getting-started/ | 01-quick-start.md、02-concepts.md、03-lifecycle.md |
| guides/ | 05-verification.md、07-governance-safeguards.md、08-dashboard.md、16-prototype-annotation.md |
| reference/ | 04-cli.md、09-config.md、10-artifacts.md、11-logs.md、14-knowledge-atlas.md |
| runbooks/ | 12-faq.md、13-self-update.md、15-dsh-harness-runbook.md |

根级 SHALL 保留 `README.md`（目录索引）与 `install.md`（部署手册附录，自仓库 docs/install.md 收编）；`docs/help/images/` 静态图片目录保持在根级。全部迁移 MUST 使用 git mv 保留文件历史，两位编号文件名 SHALL 保留不改（组内序号语义）。`docs/install.md` 旧路径 SHALL NOT 继续存在。

#### Scenario: 分组迁移齐备
- **WHEN** 递归列举 docs/help/ 下全部 .md 文件
- **THEN** 16 篇正文全部位于四组目录内且归置与上表一致，根级仅 README.md 与 install.md，docs/install.md 与全部旧平铺路径（如 docs/help/06-governance.md、docs/help/07-safeguards.md）零存在

#### Scenario: 交叉链接与锚点全量有效
- **WHEN** 抽取全部文档（含 README 与 install.md）中的相对链接与 #锚点引用
- **THEN** 链接目标以当前文档所在目录为基解析后均存在、锚点标题真实存在；旧文件名（06-governance.md、07-safeguards.md 等 16 个旧路径）全仓 grep 零命中

#### Scenario: README 分组导览
- **WHEN** 阅读 docs/help/README.md
- **THEN** 目录表按四组+附录呈现（组题：入门/指南/参考/运维手册/附录），保留「新用户入门」与「运维排查」两条 persona 阅读路径，附录区列出 install.md

### Requirement: 每篇文档元信息头
每篇正文文档与 install.md SHALL 在主标题之后的显著位置（首段前）携带元信息引用行：`> 最后更新：YYYY-MM-DD ｜ 适用版本：≥ v<仓库当前版本>`。日期取修订当日，版本号以仓库根版本定义实况为准。

#### Scenario: 元信息头在场且版本属实
- **WHEN** 检查任一篇正文文档或 install.md 的开头
- **THEN** 主标题后存在「最后更新」与「适用版本」行，版本号与仓库根当前版本一致

### Requirement: 重叠内容单源
跨文档重复的机制与数值描述 SHALL 收敛为单源呈现：

- 告警冷却期等治理数值仅在「治理与保障」篇完整呈现（06-governance.md:275 与 07-safeguards.md:140 双写点消灭，原理与数值同节）；
- Provider 隔离的配置键名与路径仅在配置参考篇出现（02-concepts.md 的 Provider 隔离节收缩为概念描述+链接，02 与 09-config.md:146,:177 三写点消灭）；
- 10-artifacts.md 与 11-logs.md 开头 SHALL 互列「本篇管什么/不管什么」边界块并互相指向。

#### Scenario: 冷却期数值单源
- **WHEN** 全目录检索告警冷却期数值口径
- **THEN** 仅「治理与保障」篇一处完整呈现，其余篇章至多以链接指向

#### Scenario: Provider 键名路径单源
- **WHEN** 全目录检索 Provider 隔离涉及的配置键名与目录路径
- **THEN** 完整键名与路径清单仅在配置参考篇出现，概念篇为概念描述+链接

#### Scenario: 边界互列在场
- **WHEN** 打开文件地图篇与日志篇开头
- **THEN** 两篇均存在「本篇管什么/不管什么」边界块且互相指向对方
