## ADDED Requirements

### Requirement: 端点形态字段透出
`GET /api/playgroup/summary` 的端点公开字段白名单 MUST 新增 `flavor`（端点形态 id；registry 条目缺 `flavor` 字段时输出 `windows`）、`viewer_kind`（`vnc` | `terminal` | null——`windows` / `android` 且有 viewer 为 `vnc`；`windows-ssh` / `linux-ssh` 且有 viewer 为 `terminal`；无 viewer 为 null）与 `terminal_available`（布尔，端点登记了 `terminal` 即为 true；终端页地址由 `viewer` 字段承载，与「页面在 viewer 基址根」契约一致）；SSH / adb 地址与凭据引用仍 MUST NOT 下发；`capabilities` 中 playgroup 新增的布尔键（`windows_ssh` / `linux_ssh` / `android` / `terminal`）MUST 原样透出，缺失键不补造。

#### Scenario: 白名单透出
- **WHEN** registry 含 `flavor` 为 `linux-ssh`、`viewer` 与 `terminal` 为终端页 URL 的端点
- **THEN** summary 输出该端点 `flavor` 为 `linux-ssh`、`viewer_kind` 为 `terminal`、`terminal_available` 为 true

#### Scenario: 旧 registry 缺字段
- **WHEN** registry 端点无 `flavor` / `terminal` 字段且有 viewer
- **THEN** 输出 `flavor` 为 `windows`、`viewer_kind` 为 `vnc`、`terminal_available` 为 false

#### Scenario: SSH 端点缺 viewer
- **WHEN** registry 端点 `flavor` 为 `linux-ssh` 且 `viewer` 缺失
- **THEN** 输出 `viewer_kind` 为 null、`terminal_available` 按 `terminal` 字段原样（前端不提供终端实况入口，反代保持既有未登记 404 语义）

#### Scenario: 敏感面不透出
- **WHEN** 检查 summary 任一端点的输出
- **THEN** 不含 `ssh`、`adb`、`creds_file`、`creds_key` 字段
