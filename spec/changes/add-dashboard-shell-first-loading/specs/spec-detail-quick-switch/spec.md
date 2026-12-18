# spec-detail-quick-switch Spec（Delta）

## MODIFIED Requirements

### Requirement: SPEC 详情页下拉切换入口
SPEC 详情页头部标题区的 SPEC 名称旁 SHALL 常驻展示一个下拉箭头按钮（不依赖项目下是否存在其他 SPEC、不依赖下拉数据是否已加载——挂载期不拉取下拉数据，无法也无需判定），点击后展开下拉面板。当该项目下除当前 SPEC 外不存在其他未归档 SPEC 时，下拉面板内 SHALL 展示「无其他 SPEC」空态（数据已到、集合为空的真实空态），箭头按钮 MUST 保留。

#### Scenario: 任意项目均展示下拉箭头
- **WHEN** 用户打开某项目下 SPEC 的详情页（无论该项目有一个或多个 SPEC）
- **THEN** SPEC 名称旁展示下拉箭头按钮；挂载期网络面板不出现 `GET /api/specs?project=` 请求

#### Scenario: 无其他 SPEC 时的空态
- **WHEN** 用户展开下拉面板，且该项目下除当前 SPEC 外无其他未归档 SPEC
- **THEN** 面板内展示「无其他 SPEC」空态（zh/en 随界面语言），箭头按钮仍保留

#### Scenario: 存在其他 SPEC 时展示列表
- **WHEN** 用户展开下拉面板，且该项目下存在至少一个其他未归档 SPEC
- **THEN** 面板以表格形式列出这些 SPEC，点击某行完成切换

### Requirement: 下拉数据加载降级
下拉列表 SHALL 复用现有 `GET /api/specs?project=` 接口，但 MUST 在下拉**首次展开时**才发起请求（详情页挂载期 MUST NOT 调用）。接口失败时详情页主体功能 MUST NOT 受影响；箭头按钮 MUST 保留，面板内展示与「无其他 SPEC」相同的空态（不另加错误文案）。

#### Scenario: 挂载期不请求下拉数据
- **WHEN** 用户进入 SPEC 详情页但不展开下拉
- **THEN** 整个详情页生命周期内网络面板不出现 `GET /api/specs?project=` 请求

#### Scenario: 首次展开时请求
- **WHEN** 用户首次点击展开下拉面板
- **THEN** 发起 `GET /api/specs?project=`，面板内展示 loading（可容忍 0.5–1s），响应后原地渲染列表

#### Scenario: 下拉数据加载失败静默降级
- **WHEN** 下拉列表接口请求失败
- **THEN** 箭头保留，面板内展示空态，SPEC 详情页主体内容与交互保持正常

## ADDED Requirements

### Requirement: 下拉数据按项目缓存
下拉数据 SHALL 按项目缓存于组件生命周期之外（模块级），SPA 会话期存活；再次展开时 MUST 立即渲染缓存列表（无 loading），缓存条目超过 30s 时在展开态同窗后台重校验并原地更新列表；MUST NOT 以 SSE 事件失效缓存。

#### Scenario: 缓存命中即显
- **WHEN** 用户展开过某项目的下拉后关闭，30s 内再次展开
- **THEN** 面板立即渲染缓存列表，不出现 loading，不发起请求

#### Scenario: 缓存过期后台重校验
- **WHEN** 某项目下拉缓存已超过 30s，用户再次展开
- **THEN** 面板立即渲染缓存列表，同时发起一次 `GET /api/specs?project=`，响应后列表原地更新（新建 / 归档的 SPEC 反映）

#### Scenario: 切换 SPEC 不重拉
- **WHEN** 用户经下拉切换到同项目另一 SPEC 后再次展开下拉
- **THEN** 使用缓存列表，不重复请求
