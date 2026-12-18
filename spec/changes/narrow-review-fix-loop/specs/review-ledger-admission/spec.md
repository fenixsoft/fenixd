## ADDED Requirements

### Requirement: 台账准入谓词

审查发现进入台账 `items.jsonl` 前 SHALL 经准入判别 `finding_admitted(finding, policy)`；`policy` 缺省 `defect`。`defect` 档下，发现满足任一条件即准入：

- `category` 以 `regression-` 为前缀（回归来源，保持既有当日重修语义）；
- 归一化后 `severity` 为 `critical` 或 `major`；
- 归一化后 `severity` 为 `minor` 且 `category` 归一化（去首尾空白、小写）后为 `correctness` 或 `security`。

其余发现（`info`、其他或空 `category` 的 `minor`、未知档位）MUST NOT 进入台账。准入判别 MUST 是纯函数，不读台账、不写台账，供 `upsert_findings` 与测试直调。

#### Scenario: major 任意类别准入

- **WHEN** 一轮审查产出 `severity=major, category=robustness` 的发现
- **THEN** 该发现准入并入账

#### Scenario: minor 仅 correctness/security 准入

- **WHEN** 同轮产出三条 minor 发现，category 分别为 `correctness`、`security`、`consistency`
- **THEN** 前两条准入并入账
- **AND** `consistency` 那条 MUST NOT 入账

#### Scenario: info 一律不准入

- **WHEN** 产出 `severity=info, category=correctness` 的发现
- **THEN** 该发现 MUST NOT 入账

#### Scenario: 回归来源豁免

- **WHEN** 回归车道产出 `category=regression-error, severity=major` 或 `regression-long-test, severity=low` 的条目
- **THEN** 两者均准入并入账，不受档位与类别限制

#### Scenario: all 档兼容旧口径

- **WHEN** `admin.code_review.ledger_admission` 为 `all`
- **THEN** 任意发现均准入，行为与本 SPEC 之前逐字节一致

### Requirement: 准入配置与回退缺省

配置键 `admin.code_review.ledger_admission` SHALL 由 `ConfigLoader.get_code_review_config` 读取并随段返回 `ledger_admission` 键：取值限 `defect` | `all`，缺省 `defect`；非字符串或词表外取值回退 `defect` 并经配置告警通道留痕，MUST NOT 阻断评审与修复主链。`.fenix/config.template.yaml` 的 `admin.code_review` 段 MUST 以注释形态列出该键与缺省值；Dashboard 设置页「质量」页签的代码质量卡 MUST 提供该键的下拉控件（两项），`config_admin` 缺省 / 合并 / 校验三处登记（词表外值 400 拒绝）。

#### Scenario: 非法值回退缺省

- **WHEN** 配置写入 `ledger_admission: everything`
- **THEN** 读取器回退 `defect` 并留一条配置告警
- **AND** 当日评审与修复链不受阻

#### Scenario: 设置页写入与回显

- **WHEN** 用户在设置页把下拉切到 `all` 并保存
- **THEN** 回读配置得到 `all`，刷新页面后下拉回显 `all`

### Requirement: 入口丢弃与计数

`upsert_findings` SHALL 在计算指纹之前对每条发现执行准入判别；不准入的发现 MUST 被跳过（不插入、不更新、不参与相似合并），并计入 `skipped_admission`。返回值在既有 `inserted` / `updated` 之外 MUST 新增 `skipped_admission`；既有键语义不变。每轮有丢弃时 MUST 留一条 warn 级日志（含 run_id、生效档位、丢弃条数）；零丢弃不留痕。`all` 档下 `skipped_admission` 恒为 0。准入过滤 MUST 对所有 `review_kind`（scheduled / manual_full / manual_window / impl-ocr / regression-fix）一致生效。

#### Scenario: 丢弃不产生台账副作用

- **WHEN** 一轮产出 100 条发现，其中 80 条为准入不准入的 info/minor
- **THEN** 台账新增 + 更新条数合计为 20
- **AND** 返回值 `skipped_admission` 为 80
- **AND** 台账文件中不存在那 80 条的任何痕迹（含 `alias_titles`）

#### Scenario: 丢弃计数随 run 收尾可见

- **WHEN** 一轮 scheduled 审查收尾且有准入丢弃
- **THEN** 收尾日志与该 run 的 run_metrics 行均携带 `admission_skipped=<n>`

### Requirement: 入账统计落盘与读侧透出

每轮审查收尾落账后 SHALL 把 `{run_id, at, policy, inserted, updated, merged_similar, skipped_admission}` 原子写入 `.fenix/code-review/ingest-stats.json`（覆盖写，flock）；`read_progress` MUST 原样透出该结构为 `ingest_stats` 字段（文件缺失或损坏时为 `null`，不抛）。项目页「质量」审查卡片 MUST 在有数据时显示一行次级文案「上轮入账：入 N / 相似合并 M / 准入丢弃 K（档位 P）」。

#### Scenario: 读侧透出

- **WHEN** 上轮审查以 `defect` 档入账 22 条、相似合并 3 条、丢弃 101 条
- **THEN** `/api/code-review/progress` 响应的 `ingest_stats.skipped_admission` 为 101
- **AND** 质量页显示「上轮入账：入 22 / 相似合并 3 / 准入丢弃 101（档位 defect）」

#### Scenario: 统计文件损坏不阻塞

- **WHEN** `ingest-stats.json` 内容不是合法 JSON
- **THEN** `read_progress` 返回 `ingest_stats: null`，进度其余字段照常
