## ADDED Requirements

### Requirement: 帮助中心图片服务
帮助中心文档 API SHALL 提供图片读取端点 `GET /api/help/image?name=<相对路径>`，使 docs/help/ 内文档引用的本地图片可被帮助中心渲染。端点安全口径 MUST 与文档端点（`_api_help_doc`，core/dashboard/routes/help_routes.py:110-155）同构：

- 文件名白名单：仅允许匹配 `^[A-Za-z0-9._/-]+\.(png|jpg|jpeg|gif|webp|svg)$` 的相对路径（允许 images/ 一层子目录），且 `resolve()` 后必须 `is_relative_to(docs/help/)`，否则 400；
- MIME 按扩展名映射：png→image/png、jpg/jpeg→image/jpeg、gif→image/gif、webp→image/webp、svg→image/svg+xml；
- 文件不存在 → 404；读取失败 → 500。读失败响应体 MUST 为泛化文案（errno 与绝对路径仅 logger.warning 留痕、不进响应体）；`is_file()` 通过后读取遇 ENOENT/ENOTDIR 的竞态仍按 404——对齐 `_api_help_doc` 既有惯例（help_routes.py 内 code-review 4c1dd43dbfbd / e22ab64135ac 两项修复）。

#### Scenario: 合法图片返回
- **WHEN** GET /api/help/image?name=images/16-proto-annotator.png
- **THEN** 返回 200，Content-Type 为 image/png，响应体为该图片文件字节

#### Scenario: 白名单外与路径穿越拒绝
- **WHEN** GET /api/help/image?name=secret.py，或 name=../README.md，或 name=images/../../core/config.py
- **THEN** 返回 400，不读取任何文件内容

#### Scenario: 图片不存在
- **WHEN** GET /api/help/image?name=images/missing.png
- **THEN** 返回 404

### Requirement: 帮助页图片渲染
帮助中心前端 markdown 渲染 SHALL 支持 img 元素：http(s) 外链 src 原样渲染不经代理；相对路径 src 锚定 docs/help 根目录转换为图片端点 URL 后渲染为图片；无法解析的 src MUST NOT 渲染为断链图标以外的可点击链接。

#### Scenario: 16 号文档截图渲染
- **WHEN** 用户在帮助中心打开 16-prototype-annotation.md
- **THEN** 文档中 images/16-*.png 共 6 处引用全部渲染为实际图片，不再显示原始 markdown 文本

#### Scenario: 外链图片不劫持
- **WHEN** img src 为 https:// 开头的外部地址
- **THEN** 前端原样输出该 src，不经 /api/help/image 代理
