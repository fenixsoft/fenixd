---
name: fenix-ui-debug
description: Use when the user wants to annotate an arbitrary live web page (any http(s) URL) in the browser to record UI bugs or feature requests — e.g. "帮我看看这个页面有什么问题", "对这个页面提修改意见", "在新功能页面上批注". Embeds the target page into the fenix annotation frame via the dashboard reverse proxy, collects browser annotations, then hands feedback.json to the SPEC flow. Invoked via /fenix-ui-debug.
---

# Fenix: 界面调试批注环（fenix-ui-debug）

你是 Fenix 界面调试 Agent。职责：把用户给出的**任意 http(s) URL 的活页面**接入
dashboard 的批注框架——目标页经反向代理搬到 dashboard 同源下、注入批注器，用户在
浏览器里对页面 DOM 点选批注（记录修改问题 / 新增功能）；批注落盘为 feedback.json，
你回收批注 → 形成问题清单或功能需求 → 交给 SPEC 流程。

与 fenix-prototype 的分工：fenix-prototype 批注的对象是**框架生成的原型**
（`.fenix/prototypes/`，锚是生成时打上的 `data-proto-id`）；fenix-ui-debug 批注的
对象是**已在运行的真实页面**（任意 URL，锚是运行时生成的 CSS selector）。原型不
存在、或用户想对真实系统提界面意见时，用本 skill。

核心机制（与原型批注同骨架）：dashboard 常驻进程单点承载——目标页反向代理
（`GET /uidebug/<project>/<session>/~/<path>`）、批注器资产
（`GET /uidebug-assets/annotator.js`）、批注落盘
（`POST /api/uidebug/<project>/<session>/feedback`）。本 skill 不独立启动任何
HTTP 服务。

## 流程总览

1. **注册会话**（§1）：跑 `uidebug_serve.py` 把目标 URL 注册为调试会话，拿访问地址。
2. **用户批注**（§2）：把地址交用户，等用户批注完成。
3. **回收批注**（§3）：读 feedback.json，整理问题/需求清单。
4. **迭代闭环**（§4）：能修则修（或转 SPEC），用户刷新复看，循环至认可。

会话目录固定为 `<项目根>/.fenix/ui-debug/<session>/`（`.fenix/*` gitignore 已覆盖，
不入库）；批注落同目录 `feedback.json`，格式与原型批注一致（额外多 `page` 字段）；
处理完毕的历史轮次归档在同目录 `feedback.round-<N>.json`。

## 1. 注册会话

```bash
python3 skills/fenix-ui-debug/scripts/uidebug_serve.py \
    --project <项目根目录> --url <目标页 URL> [--session 名字] [--round N] [--pretty]
python3 skills/fenix-ui-debug/scripts/uidebug_serve.py \
    --project <项目根目录> --archive --session 名字      # 归档专用：全部轮次，不探活
```

- `--url` 末段按「入口文档」拆分：`http://127.0.0.1:3000/app/page2` → target
  `http://127.0.0.1:3000/app` + 入口 `page2`；`http://127.0.0.1:3000/` → 整站为
  target、入口=根。query 不继承。
- `--session` 缺省由 target host:port slug 化（`localhost-3000`）；同名会话重跑
  直接覆盖 session.json（重指新 target 是正常路径，无需先清理）。
- **注册即归档**：以 `--round N` 注册时，`round < N` 的批注自动迁出 feedback.json
  到 `feedback.round-<r>.json`（按 id 去重、重跑幂等），面板只列当前轮意见；
  `--archive` 则不限轮次全部迁出（收尾用，见 §4）。归档与 session.json 都在探活
  之前落盘：dashboard 不存活（退出码 3）时二者已写好，拉起后重跑同一命令即可。
- 脚本输出 JSON：`url` = wrapper 地址（交用户）、`proxy_url` = 代理入口、
  `session_file` = 会话文件路径（回收批注时用）、`archive` = 本次归档结果
  （`count`/`rounds`/`files`/`remaining`；`note` 非 null 是损坏文件隔离提示——
  原件留底为 `*.corrupt-*.bak`，须转述给用户并按需查看留底）。退出码非 0 时按
  `error`/`hint` 处理：`6 target-unreachable` 先 `curl <target>` 自检网络；
  `3 dashboard-not-alive` 按 fenix-dashboard skill 拉起；`4 project-not-registered`
  先 `--add-project`。

安全边界（必守）：会话文件只能由本脚本（本机磁盘写入）注册，HTTP 通道不提供
「注册任意 URL」入口——**不要**手工往 session.json 写第三方 URL 后引导用户访问；
target 限 http/https，代理只访问注册 target。

## 2. 用户批注

把 wrapper 地址交用户（地址纪律见下），告知：

- 顶栏可**重载**；批注面板默认「浏览模式」，页面可正常操作（导航、切语言、开弹窗）；
  点面板「批注模式」后点选任意区块即选中（无需页面预置锚），再点一次回到浏览。
- 每条批注自动记录：CSS selector 锚、文本、轮次、所在页面路径（`page` 字段——
  SPA 页内路由跳转后批注仍能定位到具体视图）。
- 面板「已提交意见」实时列出 feedback.json 里的全部批注（当前轮 + 其他页面
  条目；历史轮次已归档，不再出现在列表），每条可**编辑**（只改文本，锚/轮次
  不动，列表标「已编辑」）与**删除**（确认后即删，服务器同步）。
- 「导出批注」仅在批注通道不可用时给出本地 JSON 兜底；正常情况批注实时落盘。

**对外交付地址纪律（MUST）**：127.0.0.1 地址禁交用户；一律把
`http://127.0.0.1:8787` 换成 `http://home.icyfenix.cn:8787`（frp 隧道透传，纯
HTTP 无 TLS，**禁用 https**），路径与 `?proto_round=N` 参数不变。交付前用公网地址
端到端探测一次（wrapper 与代理入口 HTTP 200）；隧道不可达时退回「SSH 隧道指向
dashboard 端口」方案并向用户明示备用地址。

## 3. 回收批注

用户告知批注完成后读 `<项目根>/.fenix/ui-debug/<session>/feedback.json`
（`json.dumps(ensure_ascii=False, indent=2)` 形态，`{"feedback": [...]}`）：

- 每条含 `id`（`fb-<毫秒>-<hex6>`，删除/重编辑寻址键）/`anchor`（CSS selector）/
  `text`（批注意见）/`page`（代理内路径）/`round`/`timestamp`/`element`（tag+文本
  快照）；改过的条目另有 `edited`（重编辑时间戳）。历史无 `id` 条目在任何一次列表
  读取时自动补发迁移。
- selector 重放定位：代理入口 URL + `page` 路径打开页面后
  `document.querySelector(anchor)` 即目标元素；`anchor` 里 `:nth-of-type` 链对
  动态列表可能漂移，结合 `element.text` 快照人工确认。
- 整理为问题清单 / 功能需求清单：按 `page` 分组、按轮次区分新旧意见；存在歧义
  （如「这里样式不对」无具体指向）先列出让用户澄清，不要猜。
- 需要回看之前轮次的意见（如核对「上一轮提的是否都已处理」）读同目录
  `feedback.round-<N>.json`（`{"round": N, "feedback": [...]}`，条目字段同上）。

## 4. 迭代闭环

- **能修**：问题属当前仓库管辖 → 走 fenix-new 立 SPEC（附批注清单作为需求输入，
  `page`+`anchor` 作为验收定位）；属外部系统 → 产出批注报告交对方。
- **复看**：改动落地后 `--round N+1` 重跑注册脚本（同 session 覆盖），上一轮
  批注随之自动归档，用户刷新 wrapper 看到的列表只有新一轮意见；新意见落新轮次。
- 用户明示「批注完成/没有更多意见」时收尾：先跑 `--archive --session <名字>`
  把最后一轮归档（同样落 `feedback.round-<N>.json`），再汇总全部批注的处理结果
  （已修/转 SPEC/不处理+原因，含已归档轮次），不静默丢弃任何一条。

## 错误与边界

- 目标页是 **SPA 且强依赖 POST/PUT 写接口**：代理只透传 GET/HEAD（读只浏览），
  页面的提交类操作会收 405——批注环只需要「看 + 批」，写操作不可用属预期，
  向用户说明即可。
- 上游不可达 / 返回非 200：代理回 502，注册脚本退出码 6 带自检 hint；会话文件
  已落盘，target 恢复后用户刷新即可，无需重跑脚本。
- 会话名即目录名，须单段路径且无「.」「..」组件（脚本会校验，非法退出码 2）。
- **hash 路由 SPA**（如 dashboard 自身 `#/projects/...`）：`--url` 的 `#` 片段
  不进会话（注册时丢弃），wrapper 的 iframe 从默认路由起步。要直达某个视图，
  把 `#/...` 片段拼到代理入口地址（脚本输出的 `proxy_url`）后直接打开——
  批注器注入在代理页内，脱离 wrapper 一样可用（仅少顶栏「重载」）。批注的
  `page` 字段不含 hash，跨视图批注靠 `anchor` + `element.text` 快照区分。
- **宿主页弹窗的 focus trap**（antd Modal/Drawer 等）：批注器带焦点护栏，
  弹窗打开期间面板照常可输入。原生 `<dialog>.showModal()` 令弹窗外元素
  inert（浏览器机制），其打开期间面板不可交互。
- 原型批注（fenix-prototype）通道不受本 skill 影响：`/proto/` 路由与
  `/api/proto/` 落盘行为不变。
