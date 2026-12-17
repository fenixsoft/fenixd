# dashboard 写端点 token 闸与 /files/ 源码资产收窄

## 背景

code-review 台账三同域条目（core/dashboard/routes/）指出：8787 经 frp 隧道纯
HTTP 暴露公网的部署现实下，写类端点仅靠 Host 允许列表防护（Host 对
curl/脚本可任意伪造），/files/ 通道可未鉴权枚举读取已注册工作区的
.js/.json/.txt 文本资产，_send_file 对全通道文件无体量上限。

## 结论

- dashboard 写类端点（POST/DELETE 等非 GET/HEAD/OPTIONS）的凭据闸单源在
  `core/dashboard/routes/base.py`：环境变量 `FENIX_DASHBOARD_TOKEN` 配置后，
  变更类请求须携带 `X-Fenix-Token` 头（或 `?token=` 查询参数）且匹配，否则
  403。Host 允许列表（`WRITE_METHOD_HOST_ALLOWLIST`）**职责仅防浏览器侧
  DNS rebinding，不构成鉴权**。token 未配置时闸为 no-op，行为与未引入前
  完全一致；首个写请求留一行一次性 WARNING，生产部署应在 frp 隧道层配
  Basic Auth。
- `/files/` 通道的源码型资产（`.js`/`.mjs`）仅在 token 配置态放行；token
  未配置（公网隧道未鉴权态）一律 404。deck 场景的 html/css/图片/字体/数据
  资产不受影响；`/proto/` 通道（原型 annotator.js/vendor）不设此闸，公网
  原型评审工作流保持可用。白名单内文本型资产（.json/.txt 等）在 token
  配置态仍可经该通道读出——「工作区源码不经 /files/ 外泄」是失实表述。
- `_send_file`（dist 静态/截图/原型//files/ 各通道共同下发单点）有单文件
  体量上限 `_SEND_FILE_MAX_BYTES = 64MB`（stat 先行，超限 413），不做流式
  改造。
- 公网评审交付不受影响：/proto/、/screenshots/ 通道与全部 GET 读端点无
  token 要求，`FENIX_DASHBOARD_TOKEN` 配置与否都不破坏原型评审与仪表盘
  正常使用。

## 证据

- `core/dashboard/routes/base.py`：`DASHBOARD_TOKEN_ENV_VAR` 常量、
  `_dashboard_access_token`/`_write_token_allowed` 方法、`_handle_inner`
  派发入口双闸串联（Host 闸 → token 闸，失败均排空残留 body 后 403）。
- `core/dashboard/routes/static_routes.py`：`_SEND_FILE_MAX_BYTES` 与
  `_FILES_TOKEN_GATED_EXT = {".js", ".mjs"}` 类常量；`_send_file` stat 后
  超限 413 分支；`_serve_project_file` 白名单后 token 态闸。
- `/files/` 合法消费方取证：仓内唯一消费记录是
  `tests/test_dashboard_project_files_routes.py`（fenix-ppt「工作区即产物」
  deck 场景，含 runtime.js 断言——已随 token 态闸改写为未配置 404/配置态
  200 两个专项用例）；前端与 knowledge 页无 /files/ 直引。
