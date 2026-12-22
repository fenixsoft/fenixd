# 存量代码库接入

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

接入存量代码库之前，仓库约定、验证契约与知识入口要先备齐。本页以团队书签墙仓库为例，走一遍接入准备与 `verify.yaml` 的写法，并说明首个 SPEC 该怎么选。

## 接入准备

假设你要接入的是已有代码的「团队书签墙」仓库：它已经能提交链接、标题和标签，有页面也有 HTTP 接口。`/fenix-setup` 可以重复运行，会检查依赖、补齐骨架并启动 daemon；但在按下去之前，先把准备事项过一遍，首个 SPEC 会顺很多。

### 1. 仓库与运行环境

- 项目本身是 git 仓库，当前工作区干净（没有未提交修改），默认分支可以正常拉分支与建 worktree；
- 本机依赖已就绪，包括 Python 3.10+、Git 和 systemd，以及 Claude Code CLI，完整清单见[快速上手](../getting-started/01-quick-start.md)；
- 建议从一次干净的提交开始接入，这样出问题可以按分支回退。

### 2. CLAUDE.md / AGENTS.md 约定

在仓库根目录写一份 `CLAUDE.md`，把团队希望 agent 遵守的约定写清楚。它会被交互会话和 daemon 派发的 agent 读到，是项目约定的单一来源。建议至少包含：

- 本地如何构建、如何跑测试；
- 目录与模块边界、命名与代码风格；
- 哪些目录或操作不要碰；
- index-first 与知识回填的指路，写明接手排查、立项或实现前先看 `spec/knowledge/index.md`；值得沉淀的结论投递 `spec/knowledge/_inbox/`。

如果团队同时使用 dsh 通道，在仓库根放一份 `AGENTS.md` 软链到 `CLAUDE.md`，让 dsh 与 Claude Code 读到同一套约定；只用 Claude Code 时，`CLAUDE.md` 一份即可。不要把 API Key 或密码写进去。

团队书签墙的示例 `CLAUDE.md` 如下：

```markdown
# 项目约定

- 前端在 web/，接口在 app/；构建：npm run build；测试：npm run test
- 书签数据只经接口与持久层读写，不直接改数据文件绕过校验
- 接手排查、立项或实现前，先读 spec/knowledge/index.md；目录不存在时跳过
- 值得沉淀的排查或立项结论投递 spec/knowledge/_inbox/；目录不存在时先不投递、不自行创建
```

### 3. verify.yaml

验证契约写在项目根的 `.fenix/verify.yaml`，随仓库提交。不要把它留在全注释的模板态：模板态等于「尚未裁决」，首个 SPEC 进入实现或就绪阶段时会被框架提示契约未裁决，并可能唤起 Administrator 代起草。`/fenix-setup` 不会覆盖已经存在的 `verify.yaml`，所以你可以先写好再运行 setup。写法见下一节。

### 4. 知识索引

- 仓库里已经有 `spec/knowledge/index.md` 时，确认它是最新版本，agent 会按 index-first 先读它；
- 没有 `spec/knowledge/` 目录时不用手工创建，也不需硬造能力页；agent 接手任务时会静默跳过 index-first，团队约定先放在 `CLAUDE.md` 里即可。首份 SPEC 归档后，归档蒸馏会开始沉淀能力页；
- 若已有大量历史归档需要一次性沉淀，可按[知识真相源](../reference/14-knowledge-atlas.md)的回填流程处理。

### 5. 运行 /fenix-setup

准备好之后运行：

```text
/fenix-setup
```

命令会检查依赖，补齐 `.fenix/` 骨架与配置（重复运行也安全），探测构建产物路径并生成项目简介，然后在 systemd 下启动 Fenix Harness daemon。完成后用 `/fenix-status` 确认状态可读、daemon 已运行。

## 编写 verify.yaml

`.fenix/verify.yaml` 的顶层就是字段映射，没有包裹层。它向框架声明如何构建、如何启动被测实例以及何时算就绪，对应 `prepare`、`serve` 与 `ready` 三段。验证流水线在每轮验证前依次执行，并把验证场景的地址全量改写到本次启动的实例，保证测到的是新鲜构建，而不是上一次的陈旧产物或主树上常驻的旧实例。

字段要点：

- `prepare` 是可选的构建步骤列表。每步写 `run`（字符串按 shell 执行，列表按参数数组执行）和可选的 `cwd`（相对项目根，缺省为项目根）。构建失败会按验证环境错误处理，不会判成产品缺陷。
- `serve` 决定被测实例的启动方式。`kind: static` 时用 `root` 指定 URL 空间的根目录（相对项目根）；`kind: command` 时用 `cmd` 启动长驻命令，端口写 `{port}` 占位符，框架启动前分配空闲端口替换，并同时导出 `FENIX_VERIFY_PORT`。
- `ready` 是就绪探针。`url` 是相对被测实例的路径，`expect` 是期望的 2xx 状态码（缺省 200），`timeout` 是等待秒数（缺省 60）。探针通过后框架会再随机请求不存在的路径做鉴别力自检：如果响应与探针完全一样，典型是单页应用把所有路径都回退成同一页面，探针就没有鉴别力，会判就绪失败。因此不要把会被前端路由兜底的路径或 `/#/...` 哈希路由当作探针，改探真实的 API 端点。
- 路径一律写相对项目根的形式。`cwd`、`serve.root` 等都不要写绝对路径或带 `..` 的路径；`serve.root` 也不能指向项目根本体或 `.fenix/`。
- 纯 `cli` 场景集可以只写 `prepare`，不需要 `serve` 与 `ready`；包含 web 或 api 场景时，`serve` 必须有效。

完整字段约束与可选段（如全量回归 `regression`）见[验证体系](../guides/05-verification.md)与[配置参考](../reference/09-config.md)。

### 场景一：web 应用（静态前端）

如果仓库是前端应用，构建后产出静态文件，`serve` 用 `static` 模式直接伺服产物目录。契约可以这样写：

```yaml
# .fenix/verify.yaml（纯前端 web 应用）
prepare:
  - run: npm install --no-audit --no-fund
    cwd: web
  - run: npm run build
    cwd: web

serve:
  kind: static
  root: web/dist

ready:
  url: /
  expect: 200
  timeout: 60
```

说明：

- `prepare` 先装依赖再构建，避免 `package.json` 新增依赖时构建用了旧依赖；
- `serve.root` 是 URL 空间的根目录，不是「构建产物目录」本身。如果应用以 `/dist/...` 路径被访问，`root` 要取 `dist` 的父目录；上例应用以 `/` 访问，取 `web/dist` 即可；
- `static` 模式由框架内置静态服务器服务 `root`，自动分配空闲端口；若你的静态托管会把未知路径也回退成首页，`url: /` 就无法通过鉴别力自检，需要换成真实存在的接口端点，或改用带健康检查的命令型服务。

### 场景二：api 服务（命令长驻）

如果仓库是长期运行、暴露 HTTP 接口的服务，`serve` 改用 `command` 启动。契约可以这样写：

```yaml
# .fenix/verify.yaml（API 服务）
prepare:
  - run: python3 -m pip install -r requirements.txt

serve:
  kind: command
  cmd: python3 -m uvicorn app.main:app --host 127.0.0.1 --port {port}

ready:
  url: /api/health
  expect: 200
  timeout: 60
```

说明：

- `cmd` 里的 `{port}` 由框架替换成分配到的空闲端口，实例不会和主树常驻服务抢端口；不要写死 8787；
- `ready.url` 探真实的健康检查端点，上例为 `/api/health`，不要探根路径碰运气；`expect` 只支持 2xx，4xx、5xx 会等到超时；
- 启动较慢的服务可适当调大 `timeout`。

### 书签墙这类「页面 + 接口同仓」的项目

团队书签墙同时有页面和 HTTP 接口，把两份合并成一份契约。`prepare` 构建前端，`serve` 用 `command` 启动同时提供页面与接口的后端，`ready` 探真实 API 端点，不探会被前端路由兜底的页面路径。

```yaml
# .fenix/verify.yaml（团队书签墙，页面 + HTTP 接口）
prepare:
  - run: npm install --no-audit --no-fund
    cwd: web
  - run: npm run build
    cwd: web
  - run: python3 -m pip install -r requirements.txt

serve:
  kind: command
  cmd: python3 -m uvicorn app.main:app --host 127.0.0.1 --port {port}

ready:
  url: /api/health
  expect: 200
  timeout: 60
```

写完后把 `.fenix/verify.yaml` 加入版本库。之后可以在 Dashboard 设置页「验证」页签查看与编辑它，保存前会做 YAML 校验。

## 首个 SPEC 选择

首个 SPEC 的目标是**用最小成本验证整条链路在你的存量仓库上跑得通**。构建能过，实例能起，就绪探针能过，web 与 api 验证场景能跑，审批推送能落地。

因此建议挑同时满足下面条件的小需求：

- 用户能在页面上直接看到、或能通过接口直接验证；
- 改动集中在现有代码的一处，不碰数据结构迁移，不重写核心模块；
- 预期验证场景不超过 3 个，适合 fast-track。

对团队书签墙仓库，首个 SPEC 可以就是「按标签筛选」：

```text
/fenix-new --fast-track 为团队书签墙加一个按标签筛选：书签列表页顶部增加标签筛选，点击标签只显示带该标签的书签，可以清除筛选回到全部；后端提供按标签过滤的查询接口
```

它只改现有的列表页与查询接口，不迁移数据；验证时会同时用到 web 场景（点标签看列表）与 api 场景（按标签参数查接口），正好把 `verify.yaml` 里构建、服务与就绪三段都走到。如果验证时发现实例起不来或就绪探针不通过，先按提示修正 `verify.yaml`，再让 SPEC 重新验证；不要硬改状态跳过验证。

首个 SPEC 推送之后，再把成员权限、数据模型变更这类跨模块需求交给 full 标准闭环，见[路线走查](34-walk-through-three-routes.md)与[小改动场景](30-make-a-small-change.md)。

## 预期结果

- 仓库根有 `CLAUDE.md`（使用 dsh 通道时另有指向它的 `AGENTS.md`），内容覆盖构建测试方式、目录边界与知识纪律，且不含密钥。
- `.fenix/verify.yaml` 已写入并提交，不是全注释模板；Dashboard 设置页「验证」页签能正常打开它，没有「契约模板态」这类未裁决提示；`.fenix/` 其余运行时内容被 gitignore 忽略，不会误提交。
- `/fenix-status` 正常返回状态；Dashboard 项目卡片显示「运行中」（受 supervisor 托管），项目简介已生成。
- 首个 SPEC `bookmark-tag-filter` 的 .spec.yaml 标记为 `mode: fast-track`，在 Dashboard 与 `/fenix-status` 中可见；完成闭环后状态到达 `pushed`。
- 验证报告里 web 与 api 场景均通过，证据来自本次 fresh 构建并启动的实例；主分支上的书签列表页能按标签筛选，HTTP 查询接口返回过滤后的书签。
- 若仓库原本没有 `spec/knowledge/`，此时也不会凭空多出目录；首个 SPEC 归档后，知识蒸馏才会按归档内容开始建立能力页。归档与沉淀入口见[推送之后](35-after-push.md)。
