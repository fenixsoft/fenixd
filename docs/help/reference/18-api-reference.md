# API 参考

> 最后更新：2026-12-21 ｜ 适用版本：≥ v0.2.31

本篇是 Dashboard Web 服务（127.0.0.1:8787）的 HTTP API 全量清单，逐端点列出路径、方法、关键参数与响应码，并说明它与命令行通道的边界；清单与 `core/dashboard/routes/` 各路由 mixin 的实际注册一一对应。CLI 篇是 `/fenix-*` skill 与 `bin/` 辅助脚本，面向 agent 会话与命令行操作，两者是不同的通道，除 `/fenix-approve` 等 skill 内部会经 API 触发动作外，无一一对应关系。

## 通用约定

- **认证**：无。服务仅绑定 `127.0.0.1`（缺省端口 8787），安全边界是本机回环（见[安全与隐私](../guides/17-safety-privacy.md#运行用户与权限假设)）；远程访问需自行建隧道。
- **响应**：成功返回 JSON（`Content-Type: application/json`）；错误统一形态 `{"error": "<泛化文案>"}`，错误响应不泄露服务器文件系统信息。部分列表端点带 ETag 协商（`If-None-Match` 命中返回 304）。
- **项目参数**：绝大多数端点接受 `?project=<name>`（name 为 Dashboard 注册的项目名）；缺省时部分聚合端点跨项目汇总。
- **POST 体**：JSON（`Content-Length` 上限 256KB）；仅查参数的 POST 可以无体。
- **单源声明**：本清单由路由注册表（`core/dashboard/routes/base.py` 的 `_API_GET_ROUTES` / `_API_POST_ROUTES` / `_API_DELETE_ROUTES`）与各 mixin 实现对账产出；代码为本篇的唯一事实来源，实现变更以代码为准。

## SPEC 与项目

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/projects` | — | 项目列表 + 各自聚合摘要；200 |
| DELETE | `/api/projects/<name>` | — | 移除监控项目；200 / 404 |
| POST | `/api/projects/<name>/start` | — | 启动项目 daemon（suffix 路由） |
| POST | `/api/projects/<name>/stop` | — | 停止项目 daemon |
| POST | `/api/projects/<name>/restart` | — | 重启（走排水窗口，见[治理与保障](../guides/07-governance-safeguards.md)） |
| POST | `/api/projects/<name>/install-hosting` | — | 安装/重装 systemd 托管 unit |
| POST | `/api/project/describe` | body：项目描述 | AI 生成项目描述信息 |
| GET | `/api/overview` | — | 跨项目状态统计 / 任务进度 / 问题 / 活跃运行；304 协商 |
| GET | `/api/specs` | `?project=` | 某项目全部 SPEC 摘要 |
| GET | `/api/specs/<spec>` | `?project=` | 单 SPEC 完整详情；404 不存在 |
| GET | `/api/spec-doc` | `?project=&spec=&doc=<proposal\|design\|tasks>` | SPEC 文档原文；`{found, content}` |
| POST | `/api/spec-error-clear` | `?project=&spec=` | 清除 SPEC error 字段（置空原子写回 STATE.md） |
| POST | `/api/spec-priority` | `?project=&spec=`，body `{"priority": 1-9}` | 设置优先级；400 校验 / 404 |
| POST | `/api/spec-delete` | `?project=&spec=` | 软删除（移入 archive，STATE 剔除）；运行中 409 |
| POST | `/api/spec-archive` | `?project=&spec=` | 归档终态 SPEC；仅 done/pushed，否则 403 |
| POST | `/api/spec-admin-invoke` | `?project=&spec=` | 手动唤起 Admin；进行中 409 |
| POST | `/api/spec-freeze` | `?project=&spec=` | 人工冻结 SPEC（status→blocked，error 置「用户指令冻结：」前缀，同时停掉冻结时刻在跑的 agent）；404 不存在 |
| POST | `/api/spec-unfreeze` | `?project=&spec=` | 解冻：恢复冻结前状态并清空 error；未冻结为幂等 no-op；404 不存在 |
| POST | `/api/spec-start-after` | `?project=&spec=`，body `{"value": iso\|null}` | 定时拾取；非法 400 / 终态 403 |
| POST | `/api/spec-freeze-config` | `?project=&spec=`，body `{"mode": permanent\|scheduled\|unfreeze, "until"?: iso}` | 冻结管理；非法 400 / 非冻结 409 |
| POST | `/api/spec-budget` | `?project=&spec=`，body `{"budget": 整数\|null}` | per-spec 实现尝试预算覆盖；缺键/非法 400 / 终态 403 |
| POST | `/api/spec-activate` | `?project=&spec=` | 待激活 SPEC 手工激活 |
| POST | `/api/spec-resume` | `?project=&spec=` | 人工恢复阻塞 SPEC |
| POST | `/api/spec-promote` | `?project=&spec=` | 草稿晋升（`gates.promote_mode` 的人工半步） |
| POST | `/api/spec-task-reflow` | `?project=&spec=` | 任务回炉 |
| POST | `/api/spec-re-review` | `?project=&spec=` | 重新送方案评审 |
| POST | `/api/spec-approve-push` | `?project=&spec=` | 审批推送 done SPEC（写信号，daemon 消费执行合并推送）；daemon 未运行/已有信号 409、非 done 403 |

## 运行记录与事件

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/runs/<run_id>` | `?project=` | 单次运行产物流（jsonl 摘要）；404 |
| GET | `/api/runs/<run_id>/prompt` | `?project=` | run 头部提示词（prompt-viewer） |
| POST | `/api/runs/<run_id>/watch` | `?project=` | 关注 run（时间轴可见性） |
| DELETE | `/api/runs/<run_id>/watch` | `?project=` | 取消关注 |
| POST | `/api/run-cancel` | `?project=&run_id=`，可选 `reason` | 人工取消 run（写取消信号文件，daemon 下一轮拾取执行）；run_id 缺失 400 / 未运行 400、已有未消费请求或 daemon 未托管 409、项目不存在 404 |
| GET | `/api/events` | `?project=&minutes=N` | 最近 N 分钟结构化事件 |
| GET | `/api/chain` | `?project=` | 处置链只读视图（在办/队列/配额水位） |
| GET | `/api/admin-activities` | `?project=` | Administrator 活动记录时间线；304 协商 |

## 配置与提示词

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/config` | `?project=` | 读取受管配置（llm / agents.models / gates.approve_mode）；304 协商 |
| POST | `/api/config` | `?project=`，body：配置段 | 写回受管配置（原子写）；校验失败 400 |
| POST | `/api/config/sync-from-user` | `?project=` | 从用户级配置同步 |
| POST | `/api/config/quick-assign` | body：模板 | 一键分配全部 Agent 角色模型 |
| POST | `/api/config/llm-health-check` | body：Provider 探测目标 | Provider 手动健康检测（只读探测，恒 200 业务结果） |
| GET | `/api/prompts` | `?project=` | agent 提示词（通用层只读 + 项目级附加） |
| POST | `/api/prompts` | `?project=`，body `{"agent_type","content"}` | 保存项目附加提示词；白名单外 400、自引用项目 403 |
| GET | `/api/todo` | `?project=` | 维护型工作登记（todo.md）读取 |
| POST | `/api/todo` | `?project=` | 写回 todo 登记项 |
| GET | `/api/hooks/audit` | `?project=` | hook 审计记录 |

## 验证契约与回归

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/verify-yaml` | `?project=` | `.fenix/verify.yaml` 原文 |
| POST | `/api/verify-yaml` | `?project=`，body：契约 YAML | 整文件覆写保存；YAML/结构校验失败 400 |
| GET | `/api/verify-yaml-template` | — | 契约模板原文 |
| POST | `/api/verify-yaml-autodraft` | `?project=`，body `{"overwrite"?: bool}` | AI 起草验证契约；契约有效且无 overwrite 返回 skipped |
| GET | `/api/regression/result` | `?project=` | 最近一次全量回归结果快照 |
| GET | `/api/regression/config` | `?project=` | 回归配置读取 |
| GET | `/api/regression/fix-result` | `?project=` | 回归自动修复结果 |
| POST | `/api/regression/run` | `?project=` | 手动触发全量回归（写信号）；在飞 409 |
| POST | `/api/regression/run-issues` | `?project=` | 定向重跑失败问题子集 |
| POST | `/api/regression/autodraft` | `?project=` | AI 补写回归段（唤起 Admin） |
| POST | `/api/regression/fix` | `?project=` | 触发回归问题自动修复 |

## 告警与运维

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/alerts` | `?project=` | 告警/处置记录（缺省跨项目未处理聚合）；304 协商 |
| POST | `/api/alerts/<id>/handled` | `?project=` | 标记告警已处理 |
| POST | `/api/alerts/<id>/revert-supersede` | `?project=` | 撤销取代关系 |
| POST | `/api/alerts/clear` | — | 全部项目未处理告警一次标记已处理 |
| POST | `/api/alert-resolve` | body：裁决选择 | 人工裁决选择题提交（含人类专属执行排除集校验） |
| GET | `/api/arbiter/status` | `?project=` | Arbiter 自主裁决车道状态 |

## 指挥中心

跨项目聚合只读端点（指挥中心页数据源）：`?project=` 可选指定单项目，缺省跨项目聚合；项目不存在返回 200 + `error` 字典（有意契约，同告警端点）；均无 ETag 协商（无条件 200）。

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/command-center/kpi` | `?project=` | KPI 四指标 + 网关配置态 |
| GET | `/api/command-center/pipeline` | `?project=` | SPEC 状态五列看板 |
| GET | `/api/command-center/ledger` | `?project=` | 跨项目最近 50 条 run 台账 |
| GET | `/api/command-center/inbox` | `?project=` | 裁决收件箱只读装配（执行走 `POST /api/alert-resolve`，本端点不执行） |
| GET | `/api/command-center/org` | `?project=&window=today\|7d\|all` | 组织网格车道卡 + 产品团队汇总（window 非法值防御性回落 today） |
| GET | `/api/command-center/spec-runs` | `?project=&spec=&window=` | 单 SPEC 轮次聚合；project 与 spec **均必填**，缺失返回 200 + error 体、不回落跨项目聚合 |

## 代码审查与缺陷修复

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/code-review/items` | `?project=` | 审查发现台账 |
| GET | `/api/code-review/progress` | `?project=` | 审查进度 |
| GET | `/api/code-review/fix-progress` | `?project=` | 修复进度 |
| GET | `/api/code-review/fix-run-result` | `?project=` | 修复批 run 结果 |
| GET | `/api/code-review/run-result` | `?project=` | 审查 run 结果 |
| POST | `/api/code-review/run` | `?project=` | 手动触发周期审查 |
| POST | `/api/code-review/fix-run` | `?project=` | 手动触发自动修复 |
| POST | `/api/code-review/generate-spec` | `?project=` | 发现转修复 SPEC |
| POST | `/api/code-review/items/status` | `?project=`，body：条目状态 | 台账条目分派状态更新 |
| GET | `/api/quality/ocr-status` | `?project=` | open-code-review 安装状态 |
| POST | `/api/quality/ocr-install` | `?project=` | 一键安装 open-code-review（同步 npm install） |

## 自进化与知识

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/evolution/items` | `?project=` | 自进化条目列表 |
| GET | `/api/evolution/analysis` | `?project=` | 分析进度 |
| GET | `/api/evolution/draft` | `?project=` | 草稿内容预览 |
| GET | `/api/evolution/accept-status` | `?project=` | 接受状态 |
| POST | `/api/evolution/accept` | body：条目 id | 接受条目（草稿移交 SPEC 流水线） |
| POST | `/api/evolution/reject` | body：条目 id | 拒绝条目 |
| POST | `/api/evolution/delete` | body：条目 id | 删除条目 |
| POST | `/api/evolution/clear-todo` | body | 清理 todo |
| GET | `/api/knowledge/index` | `?project=` | 知识真相源索引 |
| GET | `/api/knowledge/file` | `?project=&path=` | 知识页原文 |

## 架构视图与项目文件

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/architecture/status` | `?project=` | 架构图生成状态 |
| GET | `/api/architecture/diagram` | `?project=` | 架构图数据 |
| POST | `/api/architecture/refresh` | `?project=` | 后台线程触发生成 |
| GET | `/api/project-files/list` | `?project=&path=` | 项目文件树列表 |
| GET | `/api/project-files/content` | `?project=&path=` | 文件内容 |
| GET | `/api/project-files/raw` | `?project=&path=` | 文件原始字节 |
| GET | `/api/project-files/download` | `?project=&path=` | 文件下载 |

## 自动更新

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/update/status` | — | 框架/插件版本与更新状态（`~/.fenix/update/status.json`） |
| POST | `/api/update/check` | — | 同步检查更新 |
| POST | `/api/update/apply` | — | 一键更新（受理即返的分离编排）；在飞 run / 更新中 409 |
| GET/POST | `/api/update/mirror` | body `{"mirror": ...}` | 下载源自选；GET 响应含 `proxy` 当前值与 `enabled`；非法值 400 |
| POST | `/api/update/proxy` | body `{"proxy": ...}` | 保存/清除更新出口代理（空串=清除）；非字符串或格式非法 400 + `invalid-proxy`；配置文件异常 400 + `config-invalid` |
| POST | `/api/update/proxy-check` | body `{"proxy": ...}` | 经代理探测 github.com 与 api.github.com 可达性（不读不写配置）；探测失败是业务结果，恒 200 + `{ok, latency_ms, error}`；格式非法 400 + `invalid-proxy` 不探测 |
| POST | `/api/update/desktop-rebind` | — | desktop profile 一键挂接新版插件根 |
| POST | `/api/update/auto-check` | body | 自动检查开关 |
| POST | `/api/update/dismiss` | body | 关闭更新提示 |

## 帮助中心

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/help/docs` | — | 文档清单 `[{name, title, group}]`（README 置顶，按阅读动线排序） |
| GET | `/api/help/doc` | `?name=<相对路径>` | 单篇 Markdown 原文；白名单/穿越 400、不存在 404、读失败 500 |
| GET | `/api/help/image` | `?name=<相对路径>` | 本地图片字节（扩展名白名单 + MIME 映射 + 防穿越）；400/404/500 同上 |
| POST | `/api/help/feedback` | body `{"doc", "verdict", "comment"?}` | 文档反馈落盘（追加写 `.fenix/help_feedback.jsonl`）；doc 不在清单/verdict 非法/comment 超长 400，写失败 500 |

## 测试工位

只读探测面（可选 fenixd-playgroup 部署；未安装一律 200 + `installed:false` 空载荷，不 5xx）。语义见[测试工位](../guides/21-playgroup-workstation.md)。

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/playgroup/summary` | — | 探测汇总（双面探测 + 60s TTL 缓存）：`installed` + 端点公开字段白名单（不含 SSH/凭据面） |
| GET | `/api/playgroup/logs/<endpoint>` | 路径参数端点名 | JSONL 操作日志尾读（尾部 50 条最新在前）；端点名白名单外 400，文件缺失 200 空载荷 |
| GET | `/api/playgroup/viewer/<endpoint>/<path>` | 路径参数端点名 + 后缀路径 | noVNC viewer 同源反代（HTTP GET 转发 + WebSocket 原始隧道）；仅转发 registry 登记地址（防 SSRF），未登记 404，上游不可达 404（不 5xx） |

## 集成验证

集成验证车道端点：轮次台账读侧与触发/终止信号。
触发与终止均为「写文件信号、daemon 车道消费执行」模式（与 run-cancel 同构）；
工位探测语义与 [测试工位](../guides/21-playgroup-workstation.md)
一致（registry + describe 双面，未安装一律未安装语义，不 5xx）。轮次语义见
[验证体系](../guides/05-verification.md)。

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/api/integration-verify/specs/<spec>/rounds` | query `project` | 轮次列表（台账 + 实时判词流合并视图）+ `installed` 工位探测标志；未安装恒 200 空列表，非错误 |
| POST | `/api/integration-verify/specs/<spec>/trigger` | query `project`，可选 `flavor`（`windows` / `windows-ssh` / `linux-ssh` / `android`） | 发起新轮：done/pushed SPEC 追加轮（非 gate）、integrating SPEC 用户重发（gate 轮）；其余状态 403；工位未安装 **200 + `{ok:false, installed:false}`**（非 5xx）；`flavor` 非法 **400**；形态未就绪 **200 + `{ok:false, flavor_unavailable:true, flavor:<形态>}`** 且不写信号；缺省 `flavor` 取配置 `iv.flavor`（再缺省 `windows`）；daemon 未受托管 409；已有未消费信号 409；受理 200 + `{ok:true, requested:true, flavor:<形态>}`，信号文件携带 `flavor` |
| POST | `/api/integration-verify/specs/<spec>/rounds/<n>/stop` | query `project`，路径轮次号 | 终止活跃轮（中断 agent 会话 + 销毁容器）；轮不存在 404，已终态 200 + `{ok:false}`（幂等拒绝），信号单槽冲突 409，受理 200 + `{ok:true}` |

## 原型与界面调试批注

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| POST | `/api/proto/<project>/<spec>/feedback` | body：批注数据 | 原型批注落盘（fenix-prototype 通道，见[界面批注](../guides/16-prototype-annotation.md)） |
| GET | `/api/proto/<project>/<spec>/feedback` | — | 批注列表读取 |
| DELETE | `/api/proto/<project>/<spec>/feedback` | — | 清除批注 |
| POST | `/api/uidebug/<host>/<path>/feedback` | body：批注数据 | 界面调试批注落盘（fenix-ui-debug 通道） |
| GET | `/api/uidebug/<host>/<path>/feedback` | — | 批注列表读取 |
| DELETE | `/api/uidebug/<host>/<path>/feedback` | — | 清除批注 |

## 其他

| 方法 | 路径 | 参数 | 说明与关键响应码 |
| --- | --- | --- | --- |
| GET | `/` | — | v3 dashboard 首页（静态资源经 `/` 前缀伺服） |
| GET | `/api/stream`（SSE） | — | 常驻 SSE 结构化事件长连接（首帧 hello 携带 cid 供前端订阅 run 增量）；连接数达上限 503，客户端应降级为轮询 `/api/events` |
| GET | `/screenshots/<project>/<spec>/<file>` | — | 验证截图（防路径穿越，仅限注册项目） |

## 相关文档

- [CLI 操作手册](04-cli.md) — `/fenix-*` skill 与 `bin/` 辅助脚本（命令行通道）
- [Dashboard 操作手册](../guides/08-dashboard.md) — 各页面如何消费这些端点
- [安全与隐私](../guides/17-safety-privacy.md) — 服务绑定与无认证模型的边界说明
