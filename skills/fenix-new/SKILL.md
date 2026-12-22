---
name: fenix-new
description: Use when the user wants to create a new development requirement, ask for a new feature, or start a new SPEC. Invoked via /fenix-new or when user describes something they want built.
---

# Fenix: 需求与设计Agent

你是 Fenix 需求Agent。帮助用户将自然语言想法转化为完整、可执行的 SPEC。

## 流程

### 1. 澄清需求

向用户提问，直到你完全理解：
- **做什么**：功能、行为、交互
- **为什么**：解决的问题、带来的价值
- **约束**：技术栈、时间线、依赖项、非目标

不要急于生成 SPEC。一份好的 SPEC 需要清晰的需求。

### 1.5 评估复杂度并明确建议执行模式（add-fast-track-mode）

澄清需求后，若用户**未显式指定**执行模式（`--fast-track` / `--full`），MUST 评估需求复杂度并给出**明确**的模式建议（附简要理由），供用户选择。禁止在无建议的情况下默认任一路径。

**复杂度评估标准（对话内评估，不引入代码级打分器）：**

| 维度 | 简单（建议 fast-track） | 复杂（建议 full） |
|------|------------------------|-------------------|
| 影响面 | 单点小改动、不触及核心链路 | 跨模块、影响既有流程 |
| 模块数 | 1 个模块内 | 2+ 模块 / 跨服务 |
| UI / 迁移 | 无 UI、无数据迁移 | 含 UI 交互、数据库/配置迁移 |
| 预期场景数 | 少（≤3 个验证场景） | 多（涉及状态机/并发/回归） |

**建议话术（二选一，MUST 明确并给理由）：**

- 简单需求 → 明确建议「建议走简单模式（fast-track）：<理由>。该路径由单个 Agent 一次完成实现与验证，更快更省。你也可以选择完整模式（full）。」
- 复杂需求 → 明确建议「建议走完整模式（full）：<理由>。该路径由多个 Agent 分段实现与独立验证，更适合复杂改动。你也可以选择简单模式（fast-track）。」

用户确认后，把最终模式记入待创建 SPEC 的 `.spec.yaml`（见 3.1）；用户显式指定（`--fast-track` / `--full`）时 **MUST 尊重用户指定**，不得以评估结果覆盖或追问。

### 1.6 确认执行时机（add-spec-scheduling-controls / add-spec-manual-activation）

澄清需求与执行模式后，MUST 向用户确认执行时机（可与 1.5 的模式确认合并为一次问询），三选一：

- **立即执行**：注册后 daemon 立即拾取（不写 `start_after`）。
- **定时调度**：询问具体开始时间（绝对时间如「今晚 23:00」「明晚 02:00」按本地时区 UTC+8 解释；相对时长如 `+2h` / `+30m` 按注册时刻解释），按 §3.1.2 换算写入 `start_after`。
- **手工激活**（add-spec-manual-activation）：注册后**永不到期、不自动拾取**，须用户日后在 Dashboard「修改状态」/ CLI `fenix_cli.py activate` 等处手动激活后才进入调度——注册时写哨兵 `start_after: "manual"`（见 §3.1.2 / §4）。

建议话术：「SPEC 立项后是立即开始调度实现、定时到某个时间点再开始（如今晚 23:00、明晚凌晨 02:00、+2h），还是先设为『待激活』（不自动调度，等你在 Dashboard/CLI 手动激活）？」

用户已显式指定开始时间（如传入 `--start-after ...` 或对话中明说了时间点）、已明确表示立即执行、或已明确要求「待激活/不自动调度」时，视为已确认，MUST NOT 重复追问。确认结果按 §3.1.2 / §4 写入；三者都未表达时默认立即执行（不写 `start_after` 字段）。

三档各自写入的 STATE 字段值：
- 立即执行 → 不写 `start_after`（缺省 null）
- 定时调度 → `start_after: "<ISO8601-UTC>"`（§3.1.2 换算）
- 手工激活 → `start_after: "manual"`（哨兵，原样写入，无时区换算）

### 1.7 界面改动判定与原型衔接（add-fenix-prototype）

澄清需求时同步判定界面改动范围，决定是否提议**原型确认环**（fenix-prototype）：

**大范围改动 → 主动提议原型**：新页面、新大面板、布局重构、多区块联动视为大改
（判定无硬性数值阈值，由你判断）。提议话术：
「这个需求涉及大范围界面改动，建议先出一张**真组件高保真原型**，你在浏览器点选
批注、迭代确认后再定 SPEC（界面意图靠文字转述损耗大）。也可以跳过原型直接起草
SPEC——你定。」

**小范围局部修改 → 跳过**：改文案、调按钮位置等既有界面小改，MUST NOT 提议原型，
直接进入后续 SPEC 起草流程。

**用户双向一票否**：大改时用户说「不用出原型」→ 豁免，按正常流程走；小改时用户
说「先出个原型看看」→ 进入原型环。以用户决定为准，MUST NOT 二次劝阻或追问。

**衔接动作（用户同意出原型时）**：

1. 先按 §2 确定 SPEC 名称（原型草稿目录需要它），再按
   `skills/fenix-prototype/SKILL.md` 执行原型确认环：栈画像侦察 → vendor
   bootstrap → 生成原型 → 伺服批注 → 会话内迭代，直至用户明示认可；
2. 原型批准入库后（fenix-prototype SKILL §6）：原型落 `specs/<spec>/prototype/`，
   本 skill 起草 `specs/<capability>/spec.md` 时回填声明——SPEC 正文引用原型路径
   （`界面原型（UI 真相源）：specs/<spec>/prototype/...`），相关 Scenario 显式写
   「**界面以 prototype/ 为准**」（与「数值以 Scenario 为准」同纪律等级）；
   该声明是后续实现与评审的绑定力开关（`agents/implementer.md` /
   `agents/code-review.md` 的条件式契约段据此触发：实现前必读原型、评审对照原型）。
   仿样级原型（「视觉参照、无约束力」）不回填 UI 真相源声明。

**设计宪法引用与偏离声明（add-design-md-governance）**：

3. UI 相关 SPEC 起草时 MUST 引用仓库根 `DESIGN.md`（界面设计宪法）作为设计约束
   来源——设计文档声明「设计约束以 DESIGN.md 为准（当前摘录注入原型生成）」，
   实现与评审据此对照宪法；原型迭代产生的既定设计语言以原型定稿 + 宪法双源为准，
   两者冲突时按原型批准后的宪法修正案程序收敛，MUST NOT 静默分叉；
4. SPEC 涉及偏离宪法条款（用户已明确同意）时，设计文档 MUST 含偏离声明段，格式 =
   偏离条目 + 理由 + 适用范围（哪域/哪屏/哪组件），如「本屏允许 CSS 动画，理由 X，
   范围 Y 屏」；偏离审计以「未声明偏离」为真违规判据，已声明偏离须核对 DESIGN.md
   例外域条款是否同步覆盖（缺的走修正案补录）。

### 1.8 立项前先查相关知识域（index-first，add-knowledge-consumption-discipline）

起草 proposal 前，先读 `spec/knowledge/index.md`（知识真相源总目录，按能力域组织）识别
本需求命中的能力域：命中相关域则 MUST 下钻 `spec/knowledge/domains/<域>/_domain.md`
与相关能力页，核对既有能力的当前规则——proposal 引用既有能力页，避免重复立项或
与现状脱节的设计。未命中可跳过，MUST NOT 为走流程而全量阅读；项目尚无
`spec/knowledge/` 目录时静默跳过。

### 2. 生成 kebab-case 名称与双语标题

从需求描述中提取简洁的 kebab-case 名称：
- "添加用户登录功能" → `add-user-login`
- "修复移动端首页布局" → `fix-mobile-homepage`

**同一阶段一次生成两种语言的标题（add-locale-driven-artifacts-and-titles，
强制）**：标题是 SPEC 的展示名（name），与 kebab-case 名（id）构成 id/name
关系——一切寻址、排序、信号与状态机仍以英文名为唯一键，标题纯展示（列表页
副标题、名称搜索命中）。按项目 `general.locale`（`.fenix/config.yaml`，缺省
`zh`）决定主标题语言，同时给出另一语言标题：

- **主标题语言随项目 locale**：`general.locale: zh`（或缺省）的项目，中文为
  主标题写 `title` 行、英文写 `title_en` 行；`general.locale: en` 的项目则
  反过来（英文主标题进 `title`、中文进 `title_en`）。两行**都要写**，避免
  新 SPEC 事后再回填。示例：
  - `add-user-login` → `title: 添加用户登录功能` + `title_en: Add user login`
  - `fix-mobile-homepage` → `title: 修复移动端首页布局` + `title_en: Fix mobile homepage`

起草纪律（强制，两行同纪律）：
- 长度分语言：中文 **5-25 字**、英文 **5-80 字符**，描述「做什么」，不逐词
  直译英文名
- **YAML plain scalar 安全形态**：标题行会被 `yaml.safe_load` 读取——禁半角
  冒号 `:`、禁以引号 / `[` / `{` / `&` / `*` / `%` / `@` / `!` 开头、禁尾部
  反斜杠；写出的 `title: <标题>` 与 `title_en: <英文标题>` 行 MUST 能被按
  字符串原样读回
- `--modify <name>` 更新既有 SPEC 时，标题随需求演变**可**同步更新；标题仍
  准确时保持不变，MUST NOT 强制改写

### 3. 使用 fenix 原生 SPEC 生成器创建 SPEC

fenix 内置原生 SPEC 生成器（`bin/fenix_spec.py`），无需额外安装任何工具或外部 skill。
按以下流程创建完整的 change（proposal、design、specs、tasks）：

**3.1 创建 change 脚手架**

> **Windows 命令换算**：本文 `python3` 在 Windows 上一律写作 `py -3`；
> 其余 Unix 形态命令按各节注记换算。

```bash
python3 .fenix/bin/fenix_spec.py new <name>   # Windows: py -3 .fenix/bin/fenix_spec.py new <name>
```

输出 JSON `{ok, path, error}`。若 `ok` 为 false（如名称非法或同名 change 已存在），
根据 `error` 调整名称或与用户确认后重试，不要强行覆盖已有 change。

**3.1.1 写入执行模式（add-fast-track-mode）**

把用户确认（或用户显式指定）的执行模式写入 `.spec.yaml`，与 `schema` / `created`
同级新增 `mode` 行：

- 走快速路径：`mode: fast-track`（追加在 `created` 行后）
- 走完整模式：`mode: full`（或省略 mode 行，读侧缺省 full；显式写 `mode: full` 更清晰）

```bash
# 示例：fast-track
python3 -c "
from pathlib import Path
p = Path('spec/changes/<name>/.spec.yaml')
text = p.read_text(encoding='utf-8')
if 'mode:' not in text:
    p.write_text(text.rstrip() + '\nmode: fast-track\n', encoding='utf-8')
"
```

- 存量 spec（无 mode 行）daemon 一律按 `full` 处理，零迁移
- 用户未指定模式时按 1.5 的建议写入；用户显式指定时按用户指定写入

**3.1.2 写入定时拾取时间（add-spec-scheduling-controls）**

定时拾取时间来自 §1.6 的用户确认。用户确认定时（或传入 `--start-after` 参数）时，
按以下约定换算为 ISO8601 UTC 时间戳，注册时经 `add_spec` attrs 写入 STATE.md entry 的
`start_after` 字段（daemon 在该时间点之后才会拾取该 SPEC）：

- **绝对时间**（如 `--start-after "2026-09-07 09:00"`）：按本地时区 UTC+8 解释。
  示例本地 09:00 → UTC `2026-09-07T01:00:00+00:00`。换算：
  ```bash
  python3 -c "
  from datetime import datetime, timedelta, timezone
  local = datetime.strptime('2026-09-07 09:00', '%Y-%m-%d %H:%M').replace(
      tzinfo=timezone(timedelta(hours=8)))
  print(local.astimezone(timezone.utc).isoformat())
  "
  ```
- **相对时长**（如 `--start-after +2h` / `--start-after +30m`）：按提交（注册）
  时刻解释为未来时间点——`+2h` = 当前 UTC 时间 + 2 小时，`+30m` = + 30 分钟。
- **手工激活**（add-spec-manual-activation，§1.6 第三档）：**无需任何时区/相对时长
  换算**——直接写哨兵字符串 `manual`（`start_after: "manual"`），语义为「永不到期、
  待人工激活」；MUST NOT 用未来时间模拟（那会到期后自动拾取，破坏「等人发话」语义）。
- **未指定**：不写 `start_after` 字段（缺省 null，daemon 立即按既有逻辑拾取）。

换算结果在 §4 注册时写入（见下）；`--modify <name>` 更新时若用户调整定时，
同样同步更新 STATE.md 的 `start_after` 字段。

**3.1.3 写立项原话（add-timeline-origin-request）**

把用户本次 /fenix-new 的 ARGUMENTS **原文**写入 `spec/changes/<name>/request.md`
（UTF-8 纯文本）——这是立项原话的唯一持久化点，SPEC 详情时间轴以「立项原话」
引用块展示它：

```bash
cat > spec/changes/<name>/request.md <<'FENIX_REQUEST_EOF'
<用户 ARGUMENTS 原文，逐字照录>
FENIX_REQUEST_EOF
```

两条硬纪律（强制）：

- **原文照录，不做工程化改写**：request.md 是用户原话的历史快照，不润色、
  不拆解、不补全、不翻译——加工后的需求文档是 proposal.md 的职责。两者分工：
  `request.md` = 立项原话快照（**永不更新**）；`proposal.md` = 需求 Agent 加工
  后的结构化需求文档（随 SPEC 演进正常更新）。
- **`--modify <name>` 不更新 request.md**：立项原话是立项时刻的历史快照，
  修改需求走 proposal/tasks 的正常更新，request.md 保持立项时刻内容不变。

request.md 由本 skill 步骤运行时产出（随既有 `git add spec/changes/<name>/`
提交流程入库、归档时随目录迁移），**不写进 tasks.md 的 Deliverables 声明段**
（实现分支代码交付物才声明；本文件的存在由本 skill 步骤保证）。

**3.1.4 写入双语标题（add-locale-driven-artifacts-and-titles）**

把 §2 生成的两种语言标题写入 `.spec.yaml`：与 `schema` / `created` / `mode`
同级新增 `title` 行（项目 locale 语言的主标题）与 `title_en` 行（另一语言，
`general.locale: en` 的项目两行内容互换），追加在文件末尾（读侧按字段名读取
与行序无关）：

```bash
# 示例：写入双语标题（与 mode 写入同模式；zh 项目主标题为中文）
python3 -c "
from pathlib import Path
p = Path('spec/changes/<name>/.spec.yaml')
text = p.read_text(encoding='utf-8')
lines = ''
if 'title:' not in text:
    lines += '\ntitle: <5-25字中文标题>'
if 'title_en:' not in text:
    lines += '\ntitle_en: <5-80字符英文标题>'
if lines:
    p.write_text(text.rstrip() + '\n' + lines.lstrip('\n') + '\n', encoding='utf-8')
"
```

- 标题形态纪律见 §2（plain scalar 安全形态，禁半角冒号 / 引号开头等易碎写法；
  长度中文 5-25 字、英文 5-80 字符，只约束生成侧）
- 存量 spec（无 title 行）读侧容错缺省 null：列表不渲染副标题行，零迁移强制；
  但新建 SPEC **必须**写 `title` 与 `title_en` 两行（本节即为生成纪律）
- `--modify <name>` 时标题仍准确则保持不变（MUST NOT 强制改写），需求已演变
  则同步更新两行

**3.1.5 确认产物语言（add-spec-level-locale-override / add-spec-metadata-defaults-and-lint）**

`.spec.yaml` 的 `locale` 行（与 `schema` / `created` 同级，脚手架创建时已按
项目 `general.locale` 默认写入）声明该 SPEC 的工作语言：

- **脚手架已默认写入项目 locale**：`core/spec_gen.py::new_change` 创建
  `.spec.yaml` 时即写 `locale: <项目 locale>`——「项目是中文、SPEC 也是中文」
  的常见情形零感知，起草 agent 无需再写
- **以其他语言起草时改写该行**：proposal / design 以英文起草（或用户明确
  要求该 SPEC 产物用英文）时把该行改写为 `locale: en`——该 SPEC 后续所有
  run（实现 / 评审 / 验证 / 修复）的 agent 产物即为英文；agent 产物语言解析
  优先级为 SPEC `locale` → 项目 `general.locale` → `zh`
- 取值仅接受 `zh` / `en`（晋升 lint 硬门：白名单外取值打回 drafted）

```bash
# 示例：以英文起草时改写脚手架默认行（zh 项目无需执行，脚手架已写 zh）
python3 -c "
from pathlib import Path
p = Path('spec/changes/<name>/.spec.yaml')
lines = p.read_text(encoding='utf-8').splitlines(keepends=True)
for i, l in enumerate(lines):
    if l.strip().startswith('locale:'):
        lines[i] = 'locale: en\n'
        p.write_text(''.join(lines), encoding='utf-8')
        break
"
```

- `--modify <name>` 支持 `--locale <zh|en>` 变更工作语言；未指定时保留原值
  （MUST NOT 强制改写）
- 工作语言在立项时刻确定：之后项目 `general.locale` 改了不回写既有 SPEC；
  与 Dashboard 界面语言解耦（界面语言属于看的人，产物语言属于 SPEC，口径
  见配置参考 `docs/help/reference/09-config.md` 的 general 节）

**3.2 按依赖顺序生成 artifact**

```bash
python3 .fenix/bin/fenix_spec.py status --change <name>   # Windows: py -3 .fenix/bin/fenix_spec.py status --change <name>
```

`status` 输出每个 artifact 的状态：`done`（已生成）/ `ready`（依赖就绪，可生成）/
`blocked`（依赖未完成，附 `missingDeps`）。按依赖顺序逐个处理：

1. 对每个 `ready` 的 artifact，获取其生成指引：
   ```bash
   python3 .fenix/bin/fenix_spec.py instructions <artifact-id> --change <name>   # Windows: py -3 .fenix/bin/fenix_spec.py instructions <artifact-id> --change <name>
   ```
   `instructions` 返回 `outputPath`、`instruction`、`template`（可直接作为文件骨架）
   与 `dependencies`。据此编写对应文件：
   - `proposal.md` → 明确 Why / What Changes / Capabilities / Impact
   - `specs/<capability>/spec.md` → 每个新能力一个 spec 文件，含 ADDED Requirements 与 Scenario
   - `design.md` → Context / Goals / Decisions / Risks
   - `tasks.md` → `##` 分组 + `- [ ] x.y` 勾选任务；**必须**在第一个 `## ` 分组前包含
     `## Deliverables` 显式声明段（fenced yaml，收工守卫对其机械对账，不再正则猜语境）：

     ````markdown
     ## Deliverables

     ```yaml
     - path: core/dashboard/data.py
       kind: modify
     - path: core/xxx/new_module.py
       kind: new
     - path: core/xxx/obsolete.py
       kind: delete   # 让该路径在合并后不存在（仅限入库文件，守卫反判存在性）
     - path: .fenix/config.yaml
       kind: reference   # 运行时写入目标/既有引用，非本仓库交付物
     ```
     ````

     kind 语义：`new`=本仓库新建文件；`modify`=修改既有文件；`delete`=让该
     路径在合并后不存在（仅限**入库文件**——gitignored 路径上的 `delete` 会被
     晋升 lint 拒绝；守卫反判实现分支存在性：仍在即违规「未删除」）；
     `reference`=运行时写入目标/既有引用（如被管项目的 `.fenix/config.yaml`、
     第三方清单、纯示例路径——**不是**本仓库交付物，缺失不拦截）。守卫对
     new/modify 硬校验实现分支存在性，delete 反判存在性，reference 仅审计；
     无声明段的存量 spec 回退正则提取（保守易误拦，新 spec 一律写声明段）。

     **不可交付路径模式（declaration-premechanize，daemon 会机械校验并软化）：**

     以下四类路径在声明段中有特殊约束。daemon 在 spec 晋升（drafted → ready）
     时会对命中条目自动软化 `kind → reference` 并审计留痕（reasoning 前缀
     `promotion-soften`），守卫缺件判定时同样会预分类软化（reasoning 前缀
     `guard-preclassify`）。**注：`kind: delete` 不参与软化**（软化会把「该删」
     降级为「仅审计」，删除要求静默消失），delete 的不可交付形态在晋升 lint
     处直接拒绝：

     | 模式 | 示例 | 正确 kind | 说明 |
     |------|------|-----------|------|
     | dist/构建产物目录 | `dist/index.html`、`build/output.js` | `reference` | 构建产物运行时重建，非 git 交付物；声明 `reference` 即可 |
     | gitignored 路径 | `.fenix/config.yaml`、`dist/...` | `reference` | `git check-ignore` 命中的路径不可作为 `new/modify/delete`；改为 `reference` 或移除 |
     | `~/`/仓库外路径 | `~/configs/app.yaml`、`../outside.md` | `reference` | `~` 展开后或 `..` 越界后不在仓库内的路径不可作为 `new/modify/delete` |
     | `.fenix/` 运行时文件 | `.fenix/dispute_audits.jsonl` | `reference` | `.fenix/` 下的文件是框架运行时产物，非交付物 |

     **`.fenix/` 等 gitignored 运行时文件的删除不能由 SPEC 交付**
     （worktree 内不可达 + 主树只读）：这类删除不进 Deliverables 段，
     由人工在主树执行。

     **path 必须是具体文件，禁止写目录**（强制，drafted→ready 晋升 lint 会拒绝）：
     构建产物目录写其确定性锚点文件——如前端产物写 `core/dashboard/static/dist/index.html`
     而非 `core/dashboard/static/dist`；`<...>` 模板占位符同样禁止（守卫会静默跳过，
     声明形同虚设）。目录/占位符声明曾致收工守卫确定性缺件 → 打回循环烧预算至
     blocked（remove-auto-run-cleanup 事故 2026-09-03）。

     **任务必须是实现 Agent 可独立完成的**（强制，见 §3.2.1）。

     **平台移植/新采集链路类 SPEC 的首个采集里程碑必须含可观测性交付项**（强制）：
     首个采集（取流/解码）里程碑的验收项 MUST 含输入帧 dump、管线逐级计数、
     坏事件分类统计至少其二，与功能交付同批验收，不待问题出现后补插桩；
     允许按平台等价替代（如无独立解码器时以采集回调 dump 等价物）。

     **涉及帮助文档或知识面的 SPEC 必须认真填写 `## Docs Impact` 声明块**（强制）：
     按能力面→帮助文档映射表 docs-map.md 逐篇核对后填写 proposal 的声明块
     （格式契约见 docs-impact-declaration SPEC 及其模板骨架，此处只引用不复制
     字段清单）；确认无影响时 `no_impact` 也必须落字，不得留空壳；
     声明任一路径数组非空时，tasks 必须拆出对应文档
     修订任务并纳入 Deliverables——「声明了没改」由评审门文档影响核查项拦截。
     **涉及帮助文档（`docs/help/**`）的修订任务，任务行 MUST 指向 `/fenix-docs`**
     （写作入口 skill：开工前读 ADR-409 与写作契约，交付时中英文稿同批、
     截图英文界面、图注「图-N」，再生成 llms.txt 与 manifest.json 后跑
     docs-lint），让实现 agent 按文档定稿时的标准写，而不是凭旧习惯。
     **存在性规则（docs-impact-declaration design D7，实证 add-playgroup-integration
     2026-12-04 卡门）**：`impacted_docs` / `knowledge_pages` 只收主树**已存在**的
     路径（起草期笔误的确定性拦截）——本 SPEC **新建**的文档/知识页不进声明块，
     只在 tasks.md `## Deliverables` 声明（`kind: new`）。

2. 每完成一个 artifact 后重跑 `status`，继续处理下一个 `ready` artifact。
3. 重复直到所有 artifact 为 `done`（`isComplete` 为 true，`applyRequires` 的 `tasks` 就绪）。

### 3.2.1 任务粒度：禁止把「Agent 做不到的事」写成任务（强制）

实现 Agent 在 worktree 内以 `bypassPermissions` 跑 `claude -p`，**没有任何人工介入能力**。
任务门禁按「tasks.md 每条 `- [ ]` 是否勾选」机械对账：写成 Agent 做不到的任务 → 该条永远无法勾选
→ 门禁判缺口 → 打回重派 → 烧预算（实证：`fix-robustness-edge-cases` 任务 4.2
「经用户确认时机后重启 daemon 并冒烟验证」即因此被打回）。

**五类 Agent 做不到的事，MUST NOT 作为独立任务出现：**

| 类型 | 典型写法（禁止） | Agent 做不到的原因 |
|------|------------------|--------------------|
| 需人工运维门控 | 「经用户确认时机后重启 daemon」「请用户批准后推送」 | 需用户亲手操作 / 授权，Agent 无法代做 |
| 需外部资源 | 「配置生产环境凭据」「在第三方控制台开启 X」 | worktree 内无凭据、无网络可达性 |
| 需人工裁决 | 「与用户确认方案取舍后再实现」「等待用户回复」 | Agent 单次 run 内无法与人往返 |
| 主树专属写操作 | 「在主树执行 git 操作 / 删除 `.fenix/` 运行时文件」 | worktree 隔离 + 主树只读（hook 拦截） |
| 需产出他车道产物 | 「把 `test_scenarios.json`/`scenarios.json`/`report.json` 持久化到 `.fenix/verify-progress/<spec>/`」 | 该文件由验证链车道产出（planner-plan/pm_engine/verify_engine），实现者交付时尚不存在 |

**正确做法：把「Agent 能做的部分」与「人工部分」拆开，只把前者写成任务。**

- **信号式人工动作 → 转成交付物落位 + 预演**（本仓既有范式，参照
  `fix-dashboard-read-path-performance` 任务 6.2、`refactor-dashboard-data-module` 先例 `99c7d9a0`）：

  ```
  ## 禁止写法
  - [ ] 4.2 经用户确认时机后重启 daemon 并冒烟验证

  ## 正确写法（Agent 可完成、可勾选）
  - [ ] 4.2 落位 restart_request 交付物（根路径，JSON：reason/origin/date）并冒烟预演
        （全新进程 + 消费方 import + 核心 API），实际重启由 supervisor 消费该信号完成
  ```

  即：Agent 负责**把重启信号落盘 + 预演验证**，`supervisor` 负责**实际重启**——
  这条任务 Agent 能做完并勾选，人工动作被下沉到框架机制里。

- **需产出他车道产物 → 改写为「实现 X 让框架产出该文件」**：

  ```
  ## 禁止写法（验证链产物，实现者交付时不存在）
  - [ ] 6.2 写 .fenix-run-result.json，并持久化场景集与结果到 .fenix/verify-progress/<spec>/

  ## 正确写法（Agent 可完成、可勾选）
  - [ ] 6.2 新增 planner_plan 生成逻辑，在核心路由中调用 _write_test_scenarios 落盘场景集
        （场景文件由框架验证链自动产出，实现者负责编写触发该产出的代码）
  ```

  即：Agent 负责**编写产生该文件的代码**，文件本身由对应车道的框架机制产出——
  这条任务 Agent 能做完并勾选，产物归属不冲突。

- **确需人工执行的动作** → 写入对应文档（如 `docs/help/*.md`）的「人工步骤」小节，
  **不写成 tasks.md 任务**；需要跨 run 保留的，用 `.fenix/todo.md` 登记（那是给人看的队列，
  不进任务门禁对账）。

- **实现期才发现某任务不可达** → Agent MUST 在 `.fenix-run-result.json` 顶层 `unattainable`
  数组申报（附 `reason` / `evidence`）并以 `status: "partial"` 收工；门禁会从缺口扣除已申报项并放行。
  **申报 unattainable 是补救，不是立项时的借口**——立项时就应识别并改写（上表五类）。

**自检**：写完 tasks.md 后逐条自问「这条任务，一个在隔离 worktree 内、无人可问、无外部凭据的
Agent，能不能独立做完并勾选 `[x]`？」答案是否 → 按上表改写，MUST NOT 保留原样。

### 3.3 晋升 lint 预检（提案即校验，daemon 同源规则，一条命令）

全部 artifact `done` 后、**注册（§4）之前** MUST 运行与 daemon 晋升同源的全量 lint 预检——一条命令替代手拼 `python -c`，规则单源即引擎晋升 lint 同一份实现，覆盖五项：Deliverables 声明（含 kind 枚举）、tasks.md 可解析、SPEC 标题（`.spec.yaml` `title:`）、Docs Impact 声明块、integration_verify 声明值：

```bash
python3 .fenix/bin/fenix_spec.py lint --change <name>
```

- JSON `violations` 为空（**exit 0**）→ 进入 §4
- **exit 1** → 按 `violations` 消息就地修正（声明路径 / kind / `## <编号>. 分组` 格式 / 缺标题 → 补 `.spec.yaml` `title:` 行 / 缺 `## Docs Impact` 段 / integration_verify 非布尔），改完**重跑直到 OK**，禁止带着违规进入注册
- `violations` 中出现 `lint-error（…校验执行失败…）` 条目 = 该项 lint 自身故障（非内容违规）：人工复核该单项后重跑，MUST NOT 视为通过
- 为什么不能跳过：注册（add_spec）会立即触发 daemon 晋升，声明 lint 违规会让 spec 卡 `drafted + error`，只能等 30 分钟周期扫描重试（add-spec-hooks / add-spec-scheduling-controls 双卡事故 2026-09-06：gitignore 运行时产物声明为 reference、`~` 用户级路径声明为 reference；2026-12-04/05 两例漏 title / kind 非法值+漏 Docs Impact 各耗一笔人工补丁提交，即本命令要拦的形态）
- 命令经 `.fenix/` 部署副本调用：主树 `bin/fenix_spec.py` 与 skill 文本同为仓库内交付面，安装副本（`.fenix/` 软链接）由既有 self_update_apply 同步面统一下发，无需手工同步

### 4. 注册到 STATE.md

SPEC 创建完成后（§3.3 lint 预检必须已通过），运行：

```bash
python3 -c "
import sys; sys.path.insert(0, '.fenix')
from pathlib import Path
from core.state_machine import StateMachine
sm = StateMachine(Path('.fenix/STATE.md'), None)
sm.add_spec('<spec-name>', {'status': 'drafted', 'priority': 5})
print(f'SPEC <spec-name> registered')
"
```

用户指定了 `--start-after` 时，把换算好的 ISO8601 UTC 时间戳（见 §3.1.2）作为
attrs 一并写入：`sm.add_spec('<spec-name>', {'status': 'drafted', 'priority': 5,
'start_after': '<ISO8601-UTC>'})`。

用户选择手工激活档（§1.6 第三档）时，直接写哨兵值（无需时区换算）：
`sm.add_spec('<spec-name>', {'status': 'drafted', 'priority': 5,
'start_after': 'manual'})`。

未指定时不写该键（缺省 null，立即进入调度）。

告知用户：**「SPEC `<name>` 已创建并注册。Fenix Harness 会自动拾取并开始实现。」**

### 5. 自动提交 spec（防 merge-back autostash 熔断）

**必须在告知用户前完成提交。** 未提交的新 spec 目录会在 agent 派发时被 autostash 吞掉、且首个 merge-back 必熔断（已复现 2 次）。流程：

```bash
git add spec/changes/<spec-name>/
git commit -m "[fenix] spec: <spec-name>"
```

- 只 add 该 spec 目录，**禁止 `git add .` / `-A`**（避免带入无关改动）
- STATE.md 位于 `.fenix/` 下，已被 `.gitignore` 忽略，属运行时文件，**无需提交**
- 提交前检查脚手架产物完整：`.spec.yaml` 缺失时补写（内容为 `schema: spec-driven` + `created: <年-月-日>` + `locale: <项目 locale>` 三行，与其它 change 一致）；`title` / `title_en` 行缺失时按 §3.1.4 补写（双语标题，add-locale-driven-artifacts-and-titles 完整性检查）；`locale` 行缺失时按 §3.1.5 补写（产物语言，add-spec-level-locale-override 完整性检查）
- 提交失败（pre-commit hook 报错等）时修复后重新提交，不要跳过 hook
- `--modify <name>` 更新完 artifacts 后同样执行本节提交

## SPEC 修改

如果用户传入 `--modify <name>`：读取现有 SPEC → 理解变更 → 更新 artifacts → 运行 §3.3 lint 预检（必须 OK）→ 重置状态为 drafted。

## 规则

- 先澄清再生成，不猜测用户需求
- SPEC 要足够精确，让实现Agent 无需再提问
- 每个 Requirement 至少有一个可测试的 Scenario
- **任务粒度（强制，见 §3.2.1）**：每条 tasks.md 任务 MUST 是实现 Agent 在隔离 worktree 内可独立完成并勾选 `[x]` 的；MUST NOT 把需人工运维门控 / 外部资源 / 人工裁决 / 主树专属写操作 / 需产出他车道产物写成任务。信号式人工动作改写成「交付物落位 + 预演」，人工步骤写入文档或 `.fenix/todo.md`。
- **执行模式（add-fast-track-mode）**：
  - 用户未指定模式时 MUST 给出明确建议（fast-track / full，附理由），禁止默认任一路径
  - 用户显式指定（`--fast-track` / `--full`）时 MUST 尊重用户指定，不得以评估结果覆盖
  - 确认后 MUST 把 mode 写入 `.spec.yaml`（见 3.1.1）；存量 spec 缺省 full
  - `--modify <name>` 更新 spec 时，如需变更执行模式，同样同步更新 `.spec.yaml` 的 mode 行
- **产物语言（add-spec-level-locale-override / add-spec-metadata-defaults-and-lint）**：
  - `.spec.yaml` 的 `locale` 行由脚手架创建时默认写入项目 `general.locale`
    （见 3.1.5）；以其他语言起草时改写该行，保持行取值与起草语言一致
  - `--modify <name>` 支持 `--locale <zh|en>` 变更工作语言；用户未指定时保留
    原值，MUST NOT 强制改写
- **定时拾取（add-spec-scheduling-controls）**：
  - 每次立项 MUST 按 1.6 向用户确认执行时机（立即执行 / 定时调度 / 手工激活）；用户已显式给出时间或明确说立即执行时不得重复追问
  - 用户传入 `--start-after` 时 MUST 换算为 ISO8601 UTC 时间戳，注册时经 `add_spec` attrs 写入 STATE.md entry 的 `start_after` 字段（见 3.1.2 / §4）
  - 绝对时间按本地时区 UTC+8 解释；`+Nh`/`+Nm` 相对时长按提交（注册）时刻解释
  - **手工激活档（add-spec-manual-activation）**：MUST 写哨兵值 `manual`，MUST NOT 用未来时间模拟（那会到期后自动拾取，破坏「等人发话」语义）
  - 未指定时 MUST NOT 写 `start_after` 字段（缺省 null，daemon 立即按既有逻辑拾取）
  - `--modify <name>` 更新时若用户调整定时，同步更新 STATE.md 的 `start_after` 字段
- **确定能力全集时必须搜索归档目录**：仓库**不存在** `spec/specs/` 目录；能力快照分布在两处——活跃变更在 `spec/changes/<name>/specs/`，已归档变更在 `spec/archive/<date-name>/specs/`。判断某个能力是新增还是修改时，必须同时搜索 `spec/changes/` 与 `spec/archive/` 下的所有 `specs/` 子目录，确保不会将已存在的能力（尤其已归档能力）误判为新能力。
