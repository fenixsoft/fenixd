# Dashboard 操作手册

> 最后更新：2026-12-20 ｜ 适用版本：≥ v0.2.31

本页按页面与分面逐项说明 Dashboard 的功能与操作入口，涵盖集成验证、质量门禁与设置页各页签，并指出告警处置所在的位置。

Fenix Web Dashboard 位于 `http://localhost:8787`，是跨项目的可视化监控与运维入口，日常查看进度、处理告警或调整配置都可以在这里完成。

## 启动

```text
/fenix-dashboard
```

命令会输出可直接粘贴到浏览器的访问 URL。Dashboard 进程是独立的长驻服务，由 `/fenix-dashboard` 启动或复用已有实例；目标端口被占用时由旧 dashboard 实例自动接管，不会出现两个实例抢端口。

## 侧边栏菜单

| 菜单 | 路径 | 用途 |
|------|------|------|
| 概览 | `/overview` | 跨项目状态统计、任务进度、问题、活跃运行 |
| 项目 | `/projects` | 项目列表与各项目聚合摘要 |
| 配置 | `/settings` | 配置管理、验证契约、token 预算面板（菜单名「配置」，路由仍是 /settings） |
| 运维 | `/activities` | Administrator 活动时间线 + 人工告警处置 |
| 指挥中心 | `/command-center` | 多项目执行总览：组织网格 / 管线看板 / 执行台账三视图，60s 静默轮询 |
| 帮助 | `/help` | 帮助文档中心（本文档集） |

![指挥中心：按车道组织的跨项目执行网格](../images/08-command-center.png)

## 页面逐项说明

### 概览页（/overview）

概览页是打开频率最高的一页，回答「现在整体怎么样」。它聚合跨项目的 SPEC 总数与按状态分类的计数、基于 task_done/task_total 的任务完成率、各项目的阻塞与告警计数，以及按类型分组的进行中 Agent run 列表。

![概览页：四张指标卡与跨项目台账](../images/08-overview-full.png)

#### 工位观察

概览页聚焦跨项目状态，不展示常驻的工位面板，也就是 playgroup 面板；工位观察的典型场景是「观察某个 SPEC 的集成验证过程」，因此入口放在 SPEC 详情页的集成验证时间轴节点与轮次弹窗，见下文「SPEC 详情页」，`/api/playgroup/*` 只读接口保留。各形态的命令面与实况、探测语义、agent 消费方式与软链注册见[测试工位](21-playgroup-workstation.md)。

### 项目列表页（/projects）

项目页列出所有已注册项目，每张卡片展示 daemon 健康状态、SPEC 数与状态分布，以及任务进度、验证场景数和项目简介。项目级操作也集中在这里：start/stop 启停 daemon、install-hosting 安装托管、delete 软删除与重新生成简介。

![项目页的功能开发分面：SPEC 台账、状态与模式列、任务进度与验证计数](../images/01-ledger-done.png)

#### 项目简介（中英双语）

项目简介以 `project.description` 与 `project.description_en` 两键存放于项目 `.fenix/config.yaml`，前者为中文、后者为英文，并**按界面语言自动切换显示**：中文界面显示中文简介，英文界面显示英文简介；所选语言未填写时回退到另一语言的简介，两者皆空才显示「暂无简介」。概览页台账的关键词搜索同时匹配中英文简介。简介在设置页选定具体项目后的「项目」页签维护，该页签内部名为 project-profile，分「中文简介」与「英文简介」编辑区，一次保存同时落盘两键；「AI 自动生成」一次产出中英双语并覆盖两键，仅中文有值而英文留空时英文界面回退中文。fenix-setup 初始化时自动生成双语简介。

#### SPEC 标题按界面语言选择

SPEC 标题双语存放于各 SPEC 的 `.spec.yaml`：`title`（项目 locale 语言的展示标题，见[配置参考](../reference/09-config.md#general)）与 `title_en`（英文标题，可选）两键，列表与详情接口原样下发两键，**按当前界面语言选择显示**：中文界面优先中文标题、英文界面优先英文标题；当前语言标题缺失时回退显示另一语言标题；两种标题都缺失时不渲染副标题行（主行显示 SPEC 英文名，与既有行为一致）。选择与回退在消费侧即时生效，切换界面语言无需刷新重拉。项目详情页「功能开发」分面的名称搜索同时匹配两种标题，英文界面下用中文标题关键字也能命中同一 SPEC。标题语言与 agent 产物语言（`general.locale`）解耦：界面语言跟随宿主，产物语言跟随项目配置。

#### SPEC 的 agent 产物语言（locale 字段）

`.spec.yaml` 的可选字段 `locale`（取值 `zh` / `en`）决定**该 SPEC 自己**的 agent 产物语言，优先级为 SPEC `locale` → 项目 `general.locale` → `zh`：英文起草的 SPEC 设 `locale: en` 后，它的后续 run（实现、评审、验证、修复）产出的文档、摘要、理由等一律为英文，即使项目整体是中文。该字段由脚手架创建 `.spec.yaml` 时默认写入项目 locale；/fenix-new 立项以其他语言起草时改写该行，`--modify --locale` 可改，evolution 立项的 SPEC 落盘时写当时的项目 locale。缺失或不合法时回退项目 `general.locale`，存量 SPEC 行为不变；字段缺失时晋升日志记一条告警（不计违规、不阻塞晋升），让漏字段在日志可见。注意：该字段只影响之后新产出的内容，历史 run 记录（已产出的中文摘要、理由等）是历史事实，不会随该字段改变；Dashboard 界面不展示该字段。

缺字段盘点可用英文标题回填脚本的 `report` 子命令：遍历 Dashboard 注册的全部项目，只读列出各自缺少 `title_en` 或 `locale` 的活跃 SPEC（每行输出项目名、SPEC 名、缺失字段），存在缺失时退出码 1、全部齐备时退出码 0；项目路径不可读时按「无法检查」提示并继续。脚本默认作用于当前目录（其下存在 `spec/changes/` 时），否则回退脚本所在仓库并在 stderr 打印解析到的根，`--root` 显式指定优先；`list` / `set` / `verify` 子命令按各自口径作用于同一根。

#### 托管态徽标与「安装托管」

每张卡片的 daemon 状态徽标按托管态三态渲染，数据字段为 `/api/projects` 与 `/api/overview` 返回的 `daemon` + `hosting`：

| 显示 | 托管态（hosting） | 含义 |
|------|-------------------|------|
| `运行中` | `managed` | daemon 受 supervisor 托管，restart_request / 审批推送等文件信号有消费方 |
| `运行中·未托管` | `unmanaged` | 裸 daemon：进程在跑但无 supervisor，文件信号无人消费（存量项目典型状态） |
| `未运行` | `stopped` | daemon 未运行 |

`unmanaged` 项目的操作菜单会多出「安装托管」项，一键执行「停止裸 daemon → 经 supervisor 启动」使其转入 `managed`，对已托管项目幂等返回且不重启。`unmanaged` 项目上的「重启」与「审批推送」操作会被拒绝并提示先安装托管：写文件信号前必须确认有消费者，避免信号永久滞留锁死该项目后续全部审批推送。

#### 项目详情页分面（/projects/:name）

点进项目卡片进入详情页，顶部 Tabs 分为「项目首页」「功能开发」「代码审查」「测试回归」「项目架构」与「项目知识」。其中「项目首页」是文件浏览与 README 入口，见下节；「功能开发」为默认分面，承载 SPEC 列表与状态操作；「代码审查」承载 code-review 问题台账以及手动触发等操作，见下文。各分面按 active 门控，仅在选中时拉取数据，未选中零请求。

#### 项目首页分面（只读文件浏览）

「项目首页」分面是项目的 GitHub 式只读文件浏览入口，不提供任何写操作。直接进入详情页时缺省仍选中「功能开发」，点击「项目首页」页签才加载，URL 带 `?tab=home`。页面自上而下依次是根目录最近提交条、面包屑、文件表格与 README 盒。最近提交条显示作者、短 hash 与相对时间，右端单值只读展示当前分支名，不提供切换，打开文件时不渲染；面包屑进入目录后才显示，根节点为项目名，可逐级回退。

文件表格包含名称、大小以及最近提交信息和最近提交时间四列。大小列对文件显示实际大小，自动按 B/KB/MB/GB 分档，对目录显示「目录」；最近提交时间列对无提交历史的条目显示「—」；表格排序目录先行，名称不分大小写升序；窄屏即宽度小于 768px 时仅保留名称列。行图标统一蓝色系：ts/js/py/vue/rs/go/css/json/yaml/sh/Dockerfile/.gitignore 等常用扩展名显示各自的品牌图标，md/pdf/zip/图片/音视频等显示对应类型图标，其余为通用文件图标。点击目录行进入子目录，点击文件行打开文件内容盒。文件列表、文件内容与 README 这三张卡片均为 bento 磁贴样式，发丝边框加 12px 圆角加软阴影白底，与其他页签卡片风格一致。内容盒头部为图标、文件名、类型徽标、行数与字节数以及下载按钮，正文按文件类型分路渲染。`*.md` 经与 README 相同的安全管线渲染 GFM 全文；png/jpg/jpeg/gif/webp/bmp/ico/avif/svg 等图片文件直接显示原图，不经文本通道、无截断，加载失败显示降级提示；Python/TS/JS/Go/Rust/C 族/YAML/TOML/JSON/Shell 等常见代码类型与 Makefile/Dockerfile 等构建文件以语法高亮加行号展示，主题为 oneLight；其余文件保持等宽纯文本。文本内容超 256 KB 时只渲染前 256 KB 并提示「文件过大，仅展示前 256 KB，下载查看全文」；非图片的二进制文件不预览，仅保留下载。目录条目超过 200 项时表格下方提示截断条。根目录下若存在 `README.md` / `readme.md`，则在表格下方以 GFM 语法渲染 README 盒，打开文件时隐藏，返回目录恢复。

URL 持久化由 `?tab=home&path=<路径>` 承担，它记录当前浏览位置，刷新页面、分享链接或用浏览器前进后退都能直达同一目录或文件；回到根目录时 `path` 参数移除，切回其他分面时两参都不出现。非 git 项目或暂无提交历史的项目显示空态「该项目不是 git 仓库或暂无提交历史」，不报错弹窗。后端通道为 `GET /api/project-files/list|content|download|raw`，其中 raw 是图片内联直显通道；它列出 git 可见文件与 gitignored 条目，node_modules、dist、.history 等忽略目录和文件**以灰色一并显示**且可点击进入，与可见条目同名的忽略项不标灰，`.git` 永不出现；未跟踪文件也入列表。大小列靠左对齐。

「功能开发」分面的筛选条件含页签 / 搜索词 / 状态多选 / 类型 / 已归档过滤，这些条件会写入 URL 并保持 sticky；刷新、分享链接或浏览器前进后退都能保留。解析走白名单加 fail-safe，非法参数静默忽略，不影响列表渲染。

「测试回归」分面经 `GET /api/regression/result` 读取最近一次全量回归快照 `.fenix/regression/last-run.json`，按快照状态渲染：

| 快照状态 | 展示 |
|------|------|
| 全绿，即 passed | 概览卡片展示测试路径 `cmd`、用例总数、通过数、执行时间（本地时区）与总耗时；若存在长耗时用例，即单用例耗时超过 `verify.yaml` 的 `regression.long_test_threshold_seconds`，缺省 8s，仍在其下展示长耗时用例表 |
| 存在失败 / 错误 / 超时 / 长耗时 | 概览之下渲染结果表格，逐条列出异常用例的用例名、文件:行、耗时与分类（失败 / 错误 / 超时 / 长耗时），超时用例附中止原因 |
| 未执行即 never_run，或结果不可解析即 parse_error | 展示引导态「尚未执行过全量回归」或「结果不可解析 + 原因」，不报错、不显示空表 |

分面不承载周期开关，周期开关归设置页「质量」页签；分面提供「立即执行全量回归」按钮，点击后经 `POST /api/regression/run` 写 `.fenix/regression_request.json` 信号，由 daemon 主循环消费，不在 HTTP 线程内同步跑，回归可运行 1800s。运行中态以服务端快照的 `running` 字段为准，并结合标记新鲜度判定，跨刷新不丢失。

结果存在失败、错误或超时条目时，分面提供「自动修复回归问题」按钮。点击后写 `.fenix/code_fix_request.json` 信号，由 daemon 消费；按钮进入受理 → 执行 → 完成的回链轮询，约 1 秒间隔。修复执行进度由「代码修复进度卡」展示，它读取 `.fenix/code-review/fix-progress.json` 与 fix-deferred 台账状态；进度卡为**条级**粒度，done/total 逐条可见，并合成 code-fix run 的启动阶段一并呈现，例如选批与 WIP 预检等前置阶段。失败、错误以及超时与长耗时用例以 `regression-` 前缀转入 code-fix 台账，超时条目锚定 `verify.yaml` 的 regression 配置，同一指纹复发会自动重开条目。

「代码审查」分面是代码审查问题台账的展示与操作入口，提供「全库审查」「当期审查」「自动修复」「生成修复 SPEC」与「全部忽略」，其中「生成修复 SPEC」带确认框三档。手动触发的受理是异步回链的，请求受理后按 `started` / `dropped` / `failed` 三态反馈，分别表示已受理开跑、判重复或窗口外丢弃、受理失败。受理窗口内重复触发返回 409 `code_review_ack_pending`，表示上一轮仍处窗口内且无新 run；前端对应禁用按钮并两段轮询，受理凭据落 `.fenix/code-review/code_review_request_result.json`。台账条目支持以 `[fenix-ignore:<item_id>] <理由>` 注释固化误报裁决，审查 LLM 复核时不得再上报；「全部忽略」批量置 ignored 终态，code-fix 只对可豁免的拒绝理由走忽略处理，即 false_positive 与 not_worth_fixing。问题表中部分条目的标题旁带「复发自」标签，表示该位置此前已有条目进入已解决或已忽略终态，近期又被审查以相似措辞再次报出；框架按新条目入账使其回到修复池，标签悬浮显示原条目标识全文，便于对照旧问题确认是否为修复引入的回归。分面还显示一行「上轮入账」次级文案，按「入 N / 相似合并 M / 准入丢弃 K（档位 P）」给出最近一轮审查的落账统计：入为新增条目数，相似合并为措辞漂移归并进既有条目的条数，准入丢弃为被台账准入门挡掉的评判类条数；没有落账记录时不显示该行。丢弃计数持续偏高说明审查器上报口径漂移，见[治理与保障](07-governance-safeguards.md)。

「项目架构」分面承载按需生成的项目架构图。系统**不自动生成**：从未生成过时展示空态文案与「刷新架构图」按钮，点击后后端经 `POST /api/architecture/refresh` 仅做受理，随后起后台线程 spawn 一次性 headless agent 跑**单段**生成管线。agent 按 `agent.harness` 配置解析为 claude 或 dsh，切换后下一轮刷新即生效，无需重启；floorplan skill 随库分发于 `vendor/floorplan/`，无需安装，零网络依赖。管线流程为 floorplan 脚本机械扫描项目代码 → 按契约划分子系统并写 `architecture.json` → 构建校验迭代至通过 → 导出**自包含单文件**交互式 HTML 架构图，图内联全部脚本与样式，无外部请求。产物按项目存于 `.fenix/architecture/`，属 gitignored 运行时产物；floorplan 的中间产物在 `.fenix/architecture/floorplan/`。架构图经 `GET /api/architecture/diagram` 下发，前端以 `sandbox="allow-scripts"` 的 iframe 沙箱渲染，不带 allow-same-origin，产物脚本与主站隔离。生成期间按钮置灰并以 3 秒间隔轮询状态，接口为 `GET /api/architecture/status`；同一项目同一时间只允许一路生成在飞，重复触发返回 409。图的形态契约要求 3–9 个顶层子系统，大节点可再带子节点；要有调用与数据流；外部依赖以 external 节点表达；节点与说明中文标注。产物按「退出码 → 文件存在且非空 → 自包含 HTML 特征 → 顶层节点数 ∈ [3, 9]」机械判定，不采信 agent 自述；节点数无法提取时记空放行，可用性优先。刷新即覆盖旧图，只保留最近一次。

生成失败时这样排查。floorplan skill 随库分发于 `vendor/floorplan/`，溯源见 `VENDORED.md`，无需安装，生成零网络依赖；生成前会校验包完整性，即关键清单与构建脚本存在且非空，若报「包缺件，属部署损坏」的 failed 错误，说明部署目录缺件或损坏，对照 `vendor/floorplan/VENDORED.md` 恢复包后重新点击「刷新架构图」即可。生成采用**单段硬超时**，整个生成 run 不超过 1800 秒，超时则击杀 claude 进程及其派生子进程所在的进程组，并判 failed。**daemon 重启会中断在飞生成**，页签会把残留的「生成中」状态合成为失败并在错误中注明生成被中断，无需清理文件，直接重新点击「刷新架构图」即可。

### SPEC 详情页（/projects/:name/:spec）

详情页上半部分是 SPEC 元数据，包括状态、优先级，以及创建与更新时间、分支和 error。元数据之下是**页面级页签**：「运行时间轴」展示 run 与事件流，「场景结果」展示验证场景逐条结果，其余为「Bug 列表」「失败截图」与「Hook」。头部右侧另有集成验证入口。`.spec.yaml` 声明 `integration_verify: true` 的 SPEC 显示紫色「集成验证（立项声明）」徽标；done/pushed 或集成验证中的 SPEC 显示「触发集成验证」按钮，点击弹出确认层说明「新容器工位追加一轮 / 不影响既有 done 结论 / 容器用后即毁」，playgroup 未安装时点击则给出未安装提示，不发起轮次，也无 5xx。playgroup 上报 `windows_ssh` / `linux_ssh` / `android` 等多种工位形态时，确认层出现「工位形态」下拉，选项为 Windows 桌面 / Windows SSH / Linux SSH / Android，缺省选中配置 `iv.flavor`，配置值不在可用形态内则回退 Windows 桌面，选择结果随触发请求提交；仅 Windows 形态可用时不渲染选择器，界面与请求与既有行为一致。服务端返回「该工位形态未就绪」时，前端提示且不发起轮次。

![SPEC 详情页的 Run timeline 页签：状态转移、Agent run 节点与验证结果](../images/01-spec-timeline.png)

![SPEC 详情页的 Scenario results 页签](../images/01-spec-scenarios.png)

#### 运行时间轴的集成验证节点与轮次弹窗

SPEC 声明集成验证，或用户手动触发后，运行时间轴为**每个集成验证轮**渲染独立节点。节点内容为轮次号、运行中/通过/失败/已终止/排队中的状态 Tag，以及由容器端点、工位形态与已运行时长和触发来源组成的元信息行，工位形态取值为 Windows 桌面 / Windows SSH / Linux SSH / Android。活跃轮节点带场景进度条，显示场景进度 N/M，并附实况提示：桌面与 Android 形态为「点击节点查看实况」，Windows SSH / Linux SSH 终端形态为「点击节点查看终端实况」，不使用 VNC 专属措辞。失败节点为红色磁贴并附「失败于场景 N」注记；同一 SPEC 的多轮节点按时间并列。

点击节点打开**集成验证轮次弹窗**，其结构如下。

| 区块 | 内容 |
|------|------|
| meta 条 | 触发来源（立项声明 / done 追加 / 用户重发）、容器端点（CLI 不支持自定义 id 时标注「端点映射」）、工位形态、执行车道（Agent 车道）、场景来源与已运行时长 |
| 实况入口卡 | 默认收起，不内嵌大画面。活跃轮展示实况状态点 + 端点 + 「弹出实况窗口」按钮，点击经同源反代 `/api/playgroup/viewer/<端点>/` 在独立窗口打开实况页；弹窗由用户点击手势打开，被浏览器拦截时入口卡提示放行。实况类型由端点 `viewer_kind` 决定：桌面形态为 noVNC「桌面实况」，Android 形态为「Android 画面」，Windows SSH / Linux SSH 形态为只读「终端实况」，观察者键鼠不进入工位，终端帧按容器宽与兜底比例渲染、不依赖远端分辨率；端点未登记 viewer 时不提供实况入口。失败/已终止轮入口卡呈现「已冻结 · 容器已销毁」语义，点击打开该端点的操作日志回放，容器用后即毁，末帧与操作记录由 JSONL 留痕承担取证 |
| 集成场景清单 | 左列。Agent 车道逐项执行，每场景带时间戳与通过/运行中/待执行/失败的状态 Tag，失败场景附失败原因注记 |
| 操作日志 | 右列。playgroup JSONL 尾读，等宽字体时间序展示，坏行跳过并提示计数 |
| 页脚操作 | 活跃轮提供「终止验证」与「查看完整 JSONL 日志」；终止需确认，确认后轮次置已终止、agent 会话中断、容器销毁，终止非失败判词，立项声明 SPEC 停留集成验证。失败/被终止轮提供「重新发起集成验证」，立项声明 SPEC 处于集成验证阶段时重发轮为 gate 轮，通过才放行 done。多形态可用时重发同样先选「工位形态」，与详情页头部共用选项与缺省推导，选择随重发请求提交 |

活跃轮弹窗每 3 秒轮询刷新场景清单与日志，无整页刷新。轮次全生命周期数据也可经 `GET /api/integration-verify/specs/<spec>/rounds` 查询，见 [API 参考](../reference/18-api-reference.md)。

SPEC 的设计文档不在页面页签里，要通过**文档弹窗**查看。弹窗内的页签依次为需求背景 proposal、详细设计 design 与任务清单 tasks，以及测试场景清单和验证报告。页面级页签与弹窗页签属于不同层级，不要混淆：「Hook 页签在失败截图之后」说的是页面级页签的排列，而需求背景、详细设计等文档页签属于弹窗。

详情行工具条集中了针对单个 SPEC 的运维操作，各操作如下。

| 操作 | 说明 |
|------|------|
| 设置优先级 | 取值 1-9，P1 最高 |
| 冻结 / 解冻 | 人工冻结为 blocked 并加标记，解冻即恢复 |
| 清除错误 | 在线清除 error 字段并写回 STATE.md |
| 恢复运行 | 取消保持态 SPEC 的一键恢复：先判定能否保留实现分支，命中则保留分支续做、清零相关计数并即时唤醒派发，未命中降级为普通重派；终态、冻结或非保持态幂等拒绝 |
| 归档 | 终态 SPEC 目录移入 archive |
| 删除 | 软删除，剔除 STATE.md 条目并把目录移入 archive |
| 呼叫 Admin | 手动唤起 Administrator，写 admin_invoke_request.json |

**冻结**操作会立即终止该 SPEC 名下所有在跑的 agent，包括评审、实现、验证与修复等角色，现场经 WIP checkpoint 保全；解冻后若保留分支有未合并提交，自动在保留分支上 resume 续做，无需从零重做。**删除**操作会先停止该 SPEC 的所有在跑 agent 并等待终态，终态齐备后才移入归档目录。有在跑 agent 时删除为异步受理，API 返回 `stopping: N`，前端提示「已受理，正在停止 N 个进行中的 agent」，spec 行在完成后消失；daemon 未托管时返回 409 拒绝。

详情页还有「Hook」页签，它是页面级页签，排在「失败截图」之后。该页签的区块如下，事件与动作的完整语义见[配置参考](../reference/09-config.md#hooks)。

| 区块 | 内容 |
|------|------|
| 「生效中的 Hooks」 | 合并展示全局 hooks 与该 SPEC 的 spec 级 hooks，来源列标注「全局/本 spec」，含启停状态 |
| 「本 spec 的 Hooks」 | 对该 SPEC 的专属订阅做增删改与启停；表单为订阅事件多选 + 动作下拉 + 按动作类型显隐的参数，参数包括 Webhook URL、Shell 命令、提交信息模板、超时秒数与 legacy 目标键 |
| 「最近执行」 | 展示该 SPEC 的 hook 审计尾部，含时间、动作、结果、耗时与摘要，失败可见错误详情 |

### 质量门禁 Card

实现完成后的收尾阶段，SPEC 详情页展示「质量门禁」卡片，把收尾链的门按固定顺序排列：**full-suite** 即全量测试套件 → **frontend-build** 即前端构建 → **code-review** 即代码质量审查 → **interaction-contract** 即交互契约 → **result-artifact-gate** 即结果产物硬门 → **deliverable-guard** 即交付物守卫。

每道门的状态取值为 passed / failed / running / skipped / pending / unknown，「done」判定 = passed + skipped。其中三项落盘自 `.fenix/verify-progress/<spec>/quality-gates.json`，写入形态为嵌套 `{"gates": ...}` 对象；其余三项由框架合成。非法 JSON 或不可识别的键会落对账告警，展示层用兜底文案而不是空白。

**终态豁免**：SPEC 到达终态后 full-suite 显示 skipped，因为验证链已收口，不要求补跑；交互契约门的对比基准等于当前提交，即 merge_base == head_commit 时豁免。

**列表页联动**：项目列表页的 SPEC 行会在特定窗口显示橙色「门禁」阶段，即实现中且任务全勾但尚未了结，或验证中且交互契约审查在跑。排查「卡在哪道门」时，看详情页卡片中状态非 passed/skipped 的门，再对照验证报告与 run 记录。

**运行记录的可读性**：「运行时间轴」页签对事件流做了降噪与聚合。心跳类事件静默不显示；信息类事件渲染成语义系统条，provider 切换显示「模型路由 <model> @ <provider>（第 i/n 棒）」，瞬断重试显示退避提示；同类工具调用聚合为一组；thinking 块默认折叠，可在输出面板开关；事件过多时「加载更早事件」向前分页，不做一次性全量渲染。

### 设置页（/settings）

设置页承担配置管理职责，页签按作用域分为用户级与项目级。**用户级**有 12 个页签，选定具体项目后**追加** 3 个项目级页签，分别如下。

![设置页的 Models 页签：Provider 与模型分配](../images/08-settings-llm.png)

![设置页的 Prompts 页签：提示词正文按 Markdown 渲染](../images/08-settings-prompts.png)

![设置页的 Approvals 页签：推送审批、草稿晋升与方案评审三道门的开关](../images/08-settings-approval.png)

| 用户级页签 | 内部 key | 说明 |
|------|------|------|
| 模型 | llm | |
| 模型分配 | agents | |
| 提示词 | prompts | |
| 并行 | parallel | |
| 预算 | token | |
| 验证 | verify | |
| 质量 | quality | |
| 审批 | approval | |
| 归档 | misc | 归档管理与「真相源」卡片 |
| 系统 | system | |
| 自进化 | self-evolution | |
| 仲裁 | arbiter | 处置链配置并入本页签堆叠呈现 |

| 项目级页签 | 内部 key |
|------|------|
| 自省 | self-review |
| 项目 | project-profile |
| Hook | hook |

设置页的主要能力如下：按项目读写受管配置键 llm / agents.models / gates.approve_mode；查看与编辑 verify.yaml 验证契约；在「项目」页签维护中英双语项目简介，按界面语言自动切换显示，见[项目简介（中英双语）](#项目简介中英双语)；查看与调整 token 预算及消耗；管理提示词，即查看通用层 agents/ 提示词、编辑项目级附加提示词。「Hook」面板管理当前项目的全局 hooks，对所有 SPEC 生效，表单结构同 SPEC 详情页的 Hook 页签，并展示跨 SPEC 的最近执行记录。

「质量」页签的内部 key 为 `quality`，位于「验证」之后，承载代码质量门与周期性审查、回归设置。页签顶部是 ocr 环境探测提示，其下为**两张卡片**，节标题「代码质量」与「回归测试」置于卡片外。第一张「代码质量」卡只有单个开关「收尾代码质量审查」，对应 `verify.impl_code_review`。开启后，框架在该实现 merge-back 成功、tester 派发的同一时点自动启动收尾代码审查**异步并行车道**：审查与验证车道并行在飞，不占 agent turn，实现者无需等待；tester 判定 verified 时在 testing 出口 join 裁决。环境未安装 ocr 时自动按 unavailable 降级跳过，该开关只出现在「质量」页签。开关「周期性代码审查」对应 `admin.code_review.enabled`，**并入同一张卡片**，项目页「代码审查」分面只保留结果展示与手动触发；开启后与每日自省同周期派发 code-review agent 审查产品代码质量，问题入台账供「代码审查」分面消费。开关下方是「台账准入」下拉，对应 `admin.code_review.ledger_admission`，默认「仅缺陷（defect）」表示台账只装有限缺陷集（major 档以上，或正确性 / 安全类的 minor）；「全部（all）」恢复全量入账的旧行为，作回滚通道；两档与修复节奏门限（severity 分级挂起）分工，互不联动，见[治理与保障](07-governance-safeguards.md)。台账准入下方（审查范围选择之后）是「全仓兜底周期（天）」数字框，对应 `admin.code_review.full_every_days`，缺省 7：审查范围为当期审查（window）时，周期审查距上次全仓审查达到该天数（或从未全仓过，部署后首夜一次性全仓）自动改跑全仓审查，清掉台账积压条目并挖出改动文件的更多问题；水位只在全仓覆盖完整收尾时推进，覆盖不完整时下个周期继续兜底。`0` 表示关闭兜底，周期审查只信项目页手动全仓库审查；审查范围为全库审查（full）时数字框禁用并注明不适用。第二张「回归测试」卡的开关「周期性全量回归」对应 `admin.regression.enabled`，开启后与每日自省同周期自动执行一次全量回归，前提是项目 `.fenix/verify.yaml` 配置了 `regression` 段；结果落到 `.fenix/regression/last-run.json` 供「测试回归」分面展示。回归在同一自然日防重，与 implementer 收尾的全量套件互斥，靠主机级锁实现；项目页「立即执行全量回归」的手动触发不受本开关约束。长耗时用例阈值来自 `verify.yaml` 的 `regression.long_test_threshold_seconds`，缺省 8 秒，属项目测试体系声明，在项目页「验证」面板的 `verify.yaml` 编辑入口中调整，本卡片不提供另一处写入路径。

开关下方另有运行参数设置，键为 `verify.impl_code_review_timeout_sec` / `verify.impl_code_review_concurrency` / `verify.impl_code_review_effort`，缺省分别为 600 / 4 / `low`：

| 参数 | 说明 |
|------|------|
| 审查超时（秒） | ocr LLM 单请求超时，写入 run 级 ocr provider 配置 `custom_providers.fenix-impl.timeout_sec`，**确定性生效**；不配置时 ocr 走其内置 300s 默认，实测 8 路并发 + 300s 会撞穿首字节等待导致大面积文件级 timeout。数字输入，须正整数，单位「秒」 |
| 审查并发 | ocr 并发子任务上限，对应 `--concurrency`。实测 8 路并发同时打同一 provider 网关会把首字节延迟放大到撞穿超时线，2 路对大 diff 又明显喂不饱，缺省取 4。数字输入，须正整数 |
| 审查力度 | ocr 审查力度预设，对应 `--effort`，下拉 `low` / `medium` / `high`。`low` 更快更省但 recall 偏低，是 ocr precision 优先的刻意取舍；`medium` 为 ocr 官方默认；`high` 深度审查 |

**生效方式**：`--concurrency` 与 `--effort` 均由框架在审查车道启动时**直接注入命令行**，属车道命令注入，确定性生效，实现者无需照抄任何命令串；审查超时则写入 run 级配置，同样确定性生效。这些缺省值均比 ocr 官方默认的 300s / 8 / `medium` 更保守，宁慢勿废，用户可随时上调。

页签顶部有一行 open-code-review 环境状态，来自 `GET /api/quality/ocr-status`，按 `ocr` 命令是否在 PATH 探测。已安装时显示版本号并放行开关；未安装时显示橙色提示与「一键安装」按钮，**开关置灰不可用**，避免开启运行期必然降级跳过的开关。点「一键安装」调用 `POST /api/quality/ocr-install`，后端执行 `npm install -g @alibaba-group/open-code-review`，命令为固定字面量，无用户输入拼接，也不做提权；成功后重新探测并解锁开关，失败例如权限不足 EACCES 时返回 400 并把 npm 报错末尾透出，用户可自行 `sudo npm install -g @alibaba-group/open-code-review` 安装后刷新页面。**后端不拦「未安装时保存 `impl_code_review: true`」**：存量已勾选的配置不应因环境探测而保存失败，运行期降级语义保持不变。

「自进化」页签的内部 key 为 `self-evolution`，自上而下有两张卡片，页签内容最下方是**唯一**的右对齐「保存」按钮。点击后一次提交同时写回 `stale_code_selfheal` 与用户级作用域下的 `self_evolution` 两节配置；两张卡片内均不自带保存按钮。

第一张卡片是**代码陈旧自愈**，对应 `stale_code_selfheal`。卡内有 `enabled` 开关，缺省开启，以及 `idle_confirm_seconds` 连续空闲确认秒数，缺省 600，并附语义说明：陈旧状态、启用、托管与连续空闲达到阈值同时满足后，daemon touch `.fenix/restart_request` 触发优雅重启；未托管项目不自愈，仅维持陈旧告警。保存经页签底部唯一按钮，非布尔或非正整数秒数等非法值会被后端拒绝并返回可读错误。

第二张卡片是**建议改进项**，由新增的 `SuggestedImprovementsPanel` 承载。标题「建议改进项」位于卡片外，与第一张卡片同构，其下为功能注解。卡片内是全局配置控件：「允许框架自改进」开关对应 `self_evolution.auto_accept`，缺省关闭，开关与名称同行不换行；「每轮分析条目上限」是数字输入，范围 1..200，缺省 20，独占一行，后缀单位「条」；两者下方各有功能注解。用户级作用域可保存并写入用户级配置；项目级作用域下两项置只读并提示「全局键，请在用户级作用域修改」，此时底部保存按钮仅提交项目级可写的 `stale_code_selfheal`。

配置表单之外另有全局动作按钮「清理所有项目自省内容」，实心红底白字告警样式，项目级作用域下禁用。二次确认后调用 `POST /api/evolution/clear-todo`，把所有已发现项目的 `.fenix/todo.md` 截断为空文件但保留文件本体，只清这一份自省文本；下方条目列表读的是 `items.jsonl`，不受影响。清理也不代各项目提交 git，清空结果由下一次每日自省一并提交。无 `todo.md` 的项目计入「跳过」，单个项目失败不中断其余，完成后提示「已清空 N / 跳过 M / 失败 K 个」。

其下是跨项目建议改进项表格，列序为项目 / 日期 / 类别 / 问题 / 评估结论 / 状态 / 操作，默认按入库时间倒序；状态以中文映射显示，即待决策 / 不需要立项 / 草稿生成失败 / 已同意 / 已自动接受 / 已拒绝 / 接受失败。操作列「更多」下拉提供查看分析结论 / 查看 SPEC 草稿 / 同意 / 拒绝，其中拒绝为危险项，同意与拒绝均需二次确认弹窗；「查看分析结论」在抽屉中渲染评估结论全文，含三项判定与证据；「查看 SPEC 草稿」可切换 proposal / design / tasks / spec 文档。移动端表格横向滚动，操作列固定右侧，不做卡片式降级。

### 运维记录页（/activities）

运维记录页是告警处置的工作台。自动运维视图展示 Administrator 的活动时间线，含处置记录与结果标签；人工告警视图列出未处理的升级告警并提供「标记已处理」操作。页面顶部的横幅汇总跨项目未处理告警总数，每条告警都带有信号类型与严重度，以及证据和建议。

![运维页：处置链看板与自动运维记录](../images/08-ops.png)

## 帮助页

「帮助」菜单位于指挥中心之下，进入本文档中心。桌面端左侧是文档目录，选中项高亮，右侧为 Markdown 正文；移动端即宽度小于 768px 时正文置顶，通过顶部「文档目录」按钮打开抽屉切换。URL 采用 `#/help?doc=<name>` 形式，可以直链到具体文档，刷新或分享都不会丢失；目录点击与正文内相对链接均可完成页内切换。

![帮助页：左侧分组目录与右侧正文](../images/08-help.png)

## 安全边界

Dashboard 仅绑定 `127.0.0.1`，不对公网开放；同时它没有鉴权机制，因此不要把端口暴露到公网或不可信的内网网络。所有 API 均有防穿越校验与错误容错，不会因异常数据而 500。

## 相关文档

- [帮助中心首页](../README.md) — 返回本帮助中心
- [核心概念与架构](../getting-started/02-concepts.md) — 多项目机制
- [配置参考](../reference/09-config.md) — Dashboard 设置页与配置键映射
