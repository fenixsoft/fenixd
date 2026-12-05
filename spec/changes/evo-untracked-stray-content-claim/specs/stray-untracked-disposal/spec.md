# 能力：untracked 散件认领登记出路与首现草案分类（stray-untracked-disposal）

## ADDED Requirements

### Requirement: 内容型散件的认领登记出路

裁决注册表为 maintree_untracked_stray_escalated 提供「认领·登记白名单」选项，把人工认领的主树目录登记进 registry 的 claimed_dirs 分区，使其退出 untracked 盘点信号面。

#### Scenario: 认领后同路径退出盘点

- **WHEN** 对 escalated 告警执行 claim_register_untracked_stray
- **THEN** registry 写入 claimed_dirs 分区条目（路径前缀/claimed_by/claimed_at），resolve_note 载 registry 变更详情；认领零 git 写、零 .gitignore 追加、不触碰内容文件本体（审计留痕=registry 条目+resolve_note）；其后的周期盘点对该目录前缀剔除计数并注记 evidence

#### Scenario: 认领通道限于 escalated

- **WHEN** maintree_untracked_stray_first_sight 或 maintree_untracked_stray_stale（info 级）信号在场
- **THEN** 不接线认领裁决桶，info 信号维持只告警语义

### Requirement: 盘点对既有语义零触碰

claimed_dirs 为独立新分区；既有 whitelist「白名单脱落」分区、归因探测、宽限与升级时钟语义零改动。

#### Scenario: 白名单脱落语义不变

- **WHEN** 存在 gitignore `!` 规则放行却不在索引的脱落路径
- **THEN** 既有 whitelist 分区登记与 whitelist_untracked 信号行为不变

### Requirement: 首现草案按目录性质分类

首现提示的 gitignore 草案按目录性质区分建议：内容目录不落「运行时产物」草案，构建产物草案收敛到 tmp 子目录粒度。

#### Scenario: 内容目录不再被误标

- **WHEN** 首现盘点命中含 .md/.html 源文件且非 `.` 前缀 tmp 惯例的目录
- **THEN** 提示建议为「核对归属后提交入库或认领登记」，不生成预防性 ignore 草案

#### Scenario: 构建产物草案粒度收敛

- **WHEN** 首现盘点命中 `.` 前缀 tmp 子目录（如 site/.tmp-build）
- **THEN** 草案以该 tmp 子目录为根，不扩大到项目源码目录