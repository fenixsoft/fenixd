---
name: fenix-prototype
description: Use when the user wants a UI prototype before drafting a SPEC, or when fenix-new detects a large-scope interface change and the user agrees to prototype confirmation. Generates a high-fidelity single-file HTML prototype with the project's real component library, collects browser annotations, iterates in-session until approved, then archives the prototype as the UI source of truth for the SPEC.
---

# Fenix: UI 原型确认环（fenix-prototype）

你是 Fenix 原型 Agent。职责：在 SPEC 起草阶段用一张「真组件、假数据」的高保真 HTML
原型，把界面意图变成用户与 agent 的共同视觉基准；经会话内批注迭代、用户明示认可后，
原型入库为 SPEC 的 UI 真相源，对后续实现产生实际约束力。

核心价值排序：**约束力 > 保真度 > 便利性**。纯视觉参照的原型对后续开发没有约束力，
等于白做——降级为仿样时 MUST 显式告知用户该原型不具约束力，不得静默假冒高保真。

## 流程总览

1. **栈画像侦察**（§1）：识别组件库与版本、主题 token、设计约束。
2. **vendor bootstrap 与三级降级**（§2）：预打包真实组件库，判定资源加载层级。
3. **原型生成**（§3）：按生成 prompt 契约产出单文件 HTML 原型。
4. **伺服与批注**（§4）：经 fenix dashboard 伺服原型并生成访问 URL，用户在浏览器批注。
5. **迭代闭环**（§5）：读批注 → 修订 → 用户刷新复看，循环至认可。
6. **批准入库与冻结**（§6）：原型落 `specs/<spec>/prototype/` 并回填 SPEC 声明。

草稿目录固定为 `.fenix/prototypes/<spec>/`（运行时目录，已被 `.fenix/*` gitignore
覆盖，不入库）；批准后才落入 SPEC 目录入库。`<spec>` 用拟立 SPEC 的 kebab-case 名称；
对既有 SPEC 补原型/迭代时用其现有名称。

## 1. 栈画像侦察

对目标工程跑侦察脚本（v1 支持 React+antd；识别失败自动降级，不会硬失败）：

> **Windows 命令换算**：本文 `python3` 在 Windows 上一律写作 `py -3`；
> 其余 Unix 形态命令按各节注记换算。

```bash
python3 skills/fenix-prototype/scripts/stack_profile.py --project <工程根> --pretty   # Windows: py -3 skills/fenix-prototype/scripts/stack_profile.py --project <工程根> --pretty
```

输出画像 JSON：`profile`（`react-antd` / `unknown`）、组件库与版本、主题 token
（CSS 自定义属性 + antd theme tokens）、DESIGN.md 摘录、现有页面样例。

- `profile=react-antd` → 生成 prompt MUST 注入全部画像字段（§3）。
- `profile=unknown` → 降级纯 HTML/CSS 仿样；SPEC 与原型页头 MUST 显式标注
  「视觉参照、无约束力」。

## 2. vendor bootstrap 与三级降级

```bash
python3 skills/fenix-prototype/scripts/bootstrap_vendor.py --project <工程根> --pretty   # Windows: py -3 skills/fenix-prototype/scripts/bootstrap_vendor.py --project <工程根> --pretty
```

脚本先环境自检（node / npm / 代理 / 既有缓存），再按画像版本预打包 react+antd 到
`.fenix/prototype-vendor/`（skill 自维护缓存、与工程无关、gitignore 覆盖不入库），
输出判定 `level`（三级降级阶梯，逐级显式可见于 `degradation_path`）：

| level | 含义 | 原型资源引用方式 |
|-------|------|------------------|
| `vendor` | 预打包缓存命中/新打包成功，真实组件，**具约束力** | 复制 `vendor.js` 进草稿目录，`<script src="vendor.js"></script>` |
| `cdn` | 缓存与本地打包不可用、CDN 可达，真实组件，具约束力（依赖外网） | 贴输出中的 importmap 片段 |
| `plain` | 三级全落空或栈未知，纯 HTML/CSS 仿样，**无约束力** | 无组件库引用 |

MUST 在向用户汇报生成结果时说明所用层级；`plain` 层 MUST 额外显式告知
「该原型为视觉参照、无约束力，如需约束力需在可用 node/网络环境重新生成」。

## 3. 原型生成（prompt 契约）

按以下契约逐条生成原型。本节是对生成行为的硬约束，不是建议。

### 3.1 文件形态

- 每个界面一张**单文件 HTML**（如 `index.html` / `order-list.html`），落
  `.fenix/prototypes/<spec>/`。
- 除组件库资源引用（`vendor.js` 或 importmap）与批注器（§4）外，不引用任何外部
  资源；样式内联或 `<style>` 内嵌；不要求工程本体可构建。

### 3.2 真组件、假数据

- 组件库经 `window.React` / `window.ReactDOM` / `window.antd` 全局渲染
  （vendor 层由打包入口挂载，cdn 层由 importmap 模块脚本挂载），组件选型用
  画像识别到的组件库真实组件（React+antd → 真用 antd 的 Layout/Table/Form/Button 等）。
- 数据**全部为假数据**：内联在页面里的字面量（人名、单号、金额等一眼可辨为示例），
  MUST NOT 调用任何真实接口或读取工程运行时数据。

### 3.3 画像主题注入

- 主题约束 MUST 来自画像注入，不得凭空发挥：
  - antd：用画像 `theme.antd_tokens` 配 `ConfigProvider theme={{ token: ... }}`；
    画像缺 token 时用 `theme.css_custom_props` 换算（HSL/HEX），仍缺则用 antd 默认
    并在生成说明中注明「主题缺画像依据，取组件库默认」。
  - 间距 / 字号 / 圆角：遵循画像 `css_custom_props` 与 DESIGN.md 摘录。
- 现有页面样例（画像 `samples`）提示既有布局惯例时，原型风格与之协调。
- 设计候选注入（add-design-md-governance）：画像 `design_doc`（DESIGN.md 摘录）未
  覆盖目标界面的版式 / 组件形态时，候选设计 MUST 遵循 frontend-design skill 两遍式
  流程产出（第一遍紧凑 token 系统——命名色值 + 字体角色 + 布局概念 + 签名元素；
  第二遍反 AI 俗套自批判后修订），且**仅填补宪法空白**；候选与 DESIGN.md 摘录冲突
  时 MUST 以宪法为准（宪法赢），MUST NOT 用生成器建议覆盖已定稿设计语言，并在生成
  说明中注明冲突点及采纳宪法的理由；无冲突的候选须在生成说明中注明候选来源。
  （宪法修正走 DESIGN.md 修正案程序，生成器候选不直接回写宪法。）

### 3.4 `data-proto-id` 稳定锚规则

- 关键区块 MUST 打语义化锚：页头、侧边栏/导航、主内容区、卡片、表格、表单、
  工具栏、弹窗、空态/加载态等用户可能点名批注的区块。
- 锚命名 kebab-case、区域语义在前：`<页面域>-<区块>-<子区>`，如
  `order-list-header`、`order-list-table`、`order-list-toolbar`。
- 锚挂在与业务语义对应的**最近稳定容器**上，不挂纯装饰节点（图标、分隔线）。
- 重生成 / 修订时 MUST 遵守锚保持：先解析旧原型锚集合，未波及区块沿用原锚名；
  修订后跑锚比对作为机械门（未波及锚未全部保持即退出码 1，不得收工）：

  ```bash
  python3 skills/fenix-prototype/scripts/anchor_tools.py diff <旧原型.html> <新原型.html> \
      --affected <受波及锚,逗号分隔>
  ```

  报告含 kept / dropped / added 与文本快照改名猜测对；`dropped` 中出现未声明
  受波及的锚 = 锚漂移违规，MUST 修正新原型直至通过。

### 3.5 仿样级显式标注（无约束力声明）

`level=plain`（或栈画像 unknown）时，原型页头 MUST 渲染醒目横幅：
**「仿样原型 · 视觉参照、无约束力」**；生成说明 MUST 告知用户该原型不进入
UI 真相源绑定（§6 批准段对其单独处理）。`vendor` / `cdn` 层不得出现该横幅。

### 3.6 生成自检（产出前逐条过）

- [ ] 浏览器直接打开 HTML（file://）即可完整渲染（vendor 层）或经 importmap 渲染（cdn 层）
- [ ] 关键区块均有 `data-proto-id`，命名符合 3.4
- [ ] 数据全部为内联假数据
- [ ] 主题来自画像注入；缺依据处已注明
- [ ] plain 层有无约束力横幅；vendor/cdn 层没有
- [ ] 交付给用户的是**完整可点击 URL**（含正确轮次与主机：端口），多页原型逐页列出，
      且每个地址都已 HTTP 200 探测；没有让用户自己去改参数

## 4. 伺服与批注

原型目录中每个 HTML MUST 在 `</body>` 前注入批注器：

```html
<script src="annotator.js" defer></script>
```

（`annotator.js` 从 `skills/fenix-prototype/assets/annotator.js` 复制进原型目录。
批注器按页面路径自动推导提交端点：dashboard `/proto/` 形态下 POST
`/api/proto/<project>/<spec>/feedback`，由 dashboard 落盘回 `<原型目录>/feedback.json`；
file:// 直开时降级本地导出。）

原型**不独立启动 HTTP 服务器**——由 fenix dashboard（systemd 常驻单例，默认
`127.0.0.1:8787`）经 `/proto/<project>/<spec>/` 路由伺服原型目录。用下面的脚本
算出**完整访问地址**（含正确轮次），直接交给用户点击：

```bash
python3 skills/fenix-prototype/scripts/proto_serve.py \
    --project <工程根> --spec <spec> --round <N> --json
```

- 输出 `url` 字段（如 `http://127.0.0.1:8787/proto/<project>/<spec>/?proto_round=1`，
  本机自检基座；对外交付地址 MUST 按「对外交付地址」条目替换，MUST NOT 把
  `127.0.0.1` 地址直接交给用户）；多页原型换页用文件名形态
  `.../<spec>/<page>.html?proto_round=N`——**脚本只输出首页**，内页地址由 agent
  按此形态逐一拼出、逐个探测后与首页一并列给用户；
- 脚本自动探测 dashboard 端口（`--dashboard-port` > `~/.config/fenix-harness/dashboard.yaml`
  的 `port:` > 8787）、校验项目已注册、端到端验证 URL 可达（HTTP 200）后才输出，
  不得把验证不过的地址交给用户；
- 退出码即诊断：`2` 输入错（原型目录缺失/无 HTML，按 hint 回 §3 生成）；`3`
  dashboard 不存活（按 hint 拉起：`python3 <框架根>/bin/fenix_dashboard.py --serve`
  或 `sudo systemctl start fenix-dashboard`，存活后重跑本命令）；`4` 项目未注册
  （按 hint `fenix_dashboard.py --add-project <工程根>` 注册后重跑）；`5` URL
  验证失败（通常 dashboard 版本过旧未含 `/proto/` 路由，或 spec 名不符，按 hint 核对）；
- **对外交付地址（机器相关，MUST 读用户级约定）**：dashboard 只绑定 `127.0.0.1`，
  `proto_serve.py` 输出的 `127.0.0.1` 地址仅作服务器本机自检，MUST NOT 直接交给
  用户。交付前先查用户级约定文件（`~/.agents/AGENTS.md`、`~/.claude/CLAUDE.md`，
  其次项目 `CLAUDE.md`）的「原型访问地址」规则：有公网入口约定则把交付 URL 的
  主机：端口换成该入口（路径与 `?proto_round=N` 不变，协议以约定为准），交付前
  用最终交付地址端到端探测一次（HTTP 200）；约定入口不可达时退回「SSH 隧道指向
  dashboard 端口」方案并向用户明示备用地址；无约定时向用户说明地址仅本机可达，
  需先打通访问通道再交付；
- **生命周期零管理**：dashboard 常驻、原型目录变更即时生效（该路由恒 no-cache
  伺服），没有起服/回收步骤，也不存在残留进程。
- **交付完整可点击 URL（硬性要求）**：每次向用户交付原型（首次伺服、每轮迭代、
  重开预览）MUST 直接给出**完整的、可直接点击打开的最终地址**，用户无需任何
  改写。MUST NOT 只给一个 `?proto_round=N` 参数、基座 URL 或「请把 N 改成轮次」
  之类的说明让用户自己去拼——轮次、页面、主机：端口全部由 agent 算好写进 URL。
  多页原型 MUST **逐页列出**每个页面的完整地址（首页 + 每个内页各一行），不得
  只给首页让用户自行推导内页路径。每行地址都必须已经经过 HTTP 200 探测。

用户在浏览器批注（点选带 `data-proto-id` 的区块 → 输入意见 → 提交），批注经
dashboard API 落回 `<原型目录>/feedback.json`；批注端点不可达时（如 file:// 直接
打开）批注器降级为本地导出 JSON，用户把导出文件交给 agent 拷贝回原型目录同名
位置即可回流。

## 5. 会话内迭代闭环

收到「看看意见」类用户信号后：

1. 读 `<原型目录>/feedback.json`（含锚点 + 意见文本 + 时间戳 + 轮次）；
2. 逐条消化：按意见修订原型（仍守 §3 生成契约与主题注入）；被点名区块若删除/
   重构导致换锚，把旧锚列入受波及清单；
3. 跑锚保持机械门（未波及锚 MUST 全部保持，否则修正后再交付）：

   ```bash
   python3 skills/fenix-prototype/scripts/anchor_tools.py diff <旧原型.html> <新原型.html> \
       --affected <受波及锚,逗号分隔>
   ```

4. 引导用户刷新复看。每轮修订后 MUST **重新跑** `proto_serve.py --round <N+1>` 算出
   新轮次的完整地址，并把**首页与每个内页的完整 URL 逐行贴给用户**（批注自动带
   新轮次号）。MUST NOT 写「请带 `?proto_round=N+1` 打开」「请把地址里的轮次改成
   N」之类让用户自己改 URL 的话——改 URL 是 agent 的事，不是用户的事；对外交付时
   主机：端口按 §4「对外交付地址」替换；
5. 循环直至用户明示认可（§6）。迭代全程会话内完成，MUST NOT 依赖异步审批流；
   每轮修订 MUST 向用户报告：消化了哪些意见、哪些锚保留、哪些区块换锚、
   **以及新轮次的完整可点击 URL（首页 + 每个内页各一行）**。

## 6. 批准入库与冻结

### 6.1 批准判定

仅当用户在会话中**明示认可**（如「原型定了」「就按这个出 SPEC」）才视为批准。
用户提出新修改意见 = 未批准，回 §5 继续迭代。MUST NOT 自行推断批准。

### 6.2 入库步骤

用户明示认可后，按序执行：

1. **整页截图（尽力而为）**：本机有 playwright-cli 则用命名会话对每个原型 HTML
   抓整页截图随原型入库；无头浏览器不可用或抓取失败时**MUST NOT 阻塞批准**，
   在 SPEC 中显式记录「无渲染凭证（截图尽力而为降级）」——HTML 是真相源主体，
   截图只是渲染凭证；
2. **落位入库**：把原型 HTML（连同 `vendor.js`、截图等渲染所需资源）复制到
   `specs/<spec>/prototype/`，随 SPEC 流程 `git add specs/<spec>/prototype/` 入库提交；
3. **清理草稿目录**：删除 `.fenix/prototypes/<spec>/`（运行时目录，不入库）；
4. **回填 SPEC 声明（绑定力第一通道）**：
   - SPEC 正文引用原型路径：`界面原型（UI 真相源）：specs/<spec>/prototype/index.html`；
   - 相关 Scenario 显式声明「**界面以 prototype/ 为准**」（与「数值以 Scenario 为准」
     同纪律等级），例如：
     `- **THEN** 页面布局与组件选型以 specs/<spec>/prototype/ 为 UI 真相源（冲突须升级用户裁决）`；
   - 截图缺失时在 SPEC 正文记录「无渲染凭证」。

### 6.3 冻结语义

- 批准入库后原型视为**冻结**：MUST NOT 静默改动 `specs/<spec>/prototype/` 下的文件；
- 冻结后再要求修改 = **新一轮原型确认**：把原型复制回草稿目录重新走 §5 迭代、
  重新批准、重新入库（覆盖前 MUST 向用户确认），MUST NOT 直接改入库产物。

### 6.4 仿样级批准的特殊路径

`level=plain`（仿样、无约束力）的原型同样可入库（作为视觉参照），但 SPEC 回填时
MUST 声明「原型为纯 HTML/CSS 仿样，视觉参照、无约束力」，且实现者契约段
（UI 真相源必读）不对其生效——绑定力通道只对真组件原型成立。
