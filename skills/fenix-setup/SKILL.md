---
name: fenix-setup
description: Use when the user wants to initialize or restart the Fenix Loop Engineering Framework, including on a brand-new project that has not been initialized yet. Invoked via /fenix-setup.
---

# Fenix: 初始化与启动

设置并启动 Fenix Loop Engineering Framework。未初始化的项目会自动运行 fenix-init 生成工程骨架，无需单独执行。

## 步骤

### 1. 检查依赖

> **Windows 命令换算**：本文 `python3` 在 Windows 上一律写作 `py -3`；
> 其余 Unix 形态命令按各节注记换算。

```bash
echo "Checking dependencies..."
python3 --version 2>/dev/null || echo "MISSING: Python 3.10+"   # Windows: py -3 --version 2>/dev/null || echo "MISSING: Python 3.10+"
git --version 2>/dev/null || echo "MISSING: git"
systemctl --version 2>/dev/null | head -1 || echo "MISSING: systemd（daemon/dashboard 承载必需，add-systemd-hosting 起 tmux 承载已退役）"
which claude 2>/dev/null || echo "MISSING: claude CLI"
python3 -c "import yaml" 2>/dev/null && echo "PyYAML: OK" || { echo "Installing PyYAML..."; pip3 install pyyaml -q; }   # Windows: py -3 -c "import yaml" 2>/dev/null && echo "PyYAML: OK" || { echo "Installing PyYAML..."; pip3 install pyyaml -q; }
```

### 2. 确保项目骨架（幂等运行 fenix-init，每次都执行）

`fenix-init` 完全幂等：已存在的 config.yaml / 框架软链 / 状态文件 / verify.yaml /
spec 目录 / agent 软链一律跳过，只补齐缺失项（含 `.gitignore` 的 `.fenix/*` 规则）。
因此本步骤**每次都运行**，一次覆盖「新项目初始化」与「已初始化项目补齐缺失项」
两种情形——消除了旧逻辑「已初始化即跳过 fenix-init」导致缺失项永远补不上的缺口。

`.fenix/config.yaml` 含 API Key、`.fenix/` 下有运行时产物（run 转录、日志、agent
会话配置）与指向框架的软链，缺失 `.gitignore` 规则会导致误提交与密钥泄露，
fenix-init 会幂等确保该规则存在。无需用户单独执行 fenix-init：

```bash
if command -v fenix-init >/dev/null 2>&1; then
    # 先清理旧版 setup 可能预创建的真实空目录（rmdir 只删空目录，软链与非空目录天然安全），
    # 否则 fenix-init 的软链会因「已存在」被跳过，留下空目录顶替框架软链
    rmdir .fenix/core .fenix/bin .fenix/tests 2>/dev/null
    fenix-init
else
    echo "错误：找不到 fenix-init 命令。请先在 Fenix Harness 框架仓库运行 bash install.sh"
    exit 1
fi
```

### 3. 创建目录结构（兜底）

```bash
mkdir -p .fenix/core .fenix/logs .fenix/tests .fenix/verify-progress .fenix/screenshots .claude/agents .claude/worktrees
```

### 4. 计算本项目唯一 unit 名并检查是否已在运行

unit 名由项目根路径派生（`fenix-harness-<目录名>-<哈希>.service`，见
`python3 .fenix/bin/fenix_session.py unit`），同一台机器可同时运行多个项目的
daemon（各一条 unit），互不干扰。

```bash
UNIT_NAME=$(python3 .fenix/bin/fenix_session.py unit "$(pwd)" 2>/dev/null)   # Windows: UNIT_NAME=$(py -3 .fenix/bin/fenix_session.py unit "$(pwd)" 2>/dev/null)
if [ -z "${UNIT_NAME}" ]; then
    echo "错误：无法确定 unit 名。项目尚未初始化 .fenix，请先运行 fenix-init"
    exit 1
fi
if python3 .fenix/bin/fenix_session.py running "$(pwd)" 2>/dev/null | grep -q YES; then
    echo "Fenix Harness is already running for this project (systemd unit: ${UNIT_NAME})"
    echo "To restart: 经 Dashboard 项目页「停止」→「启动」（或 touch .fenix/restart_request 走 supervisor 优雅重启）"
    exit 0
fi
```

### 5. 生成项目简介

读取项目根目录的 `README.md`（缺失或信息不足时查看 `package.json`、`pyproject.toml` 等清单文件与目录结构），生成一句约 100 字的中文项目简介及对应的英文简介，分别写入 `.fenix/config.yaml` 的 `project.description`（中文）与 `project.description_en`（英文）字段。Dashboard 按界面语言自动切换显示两种语言；英文须是地道、自然的意译而非逐字直译，长度与中文相当。

> **兜底规则**：信息不足（空仓库、无可推断文件、无法判断项目性质）或写入出错时，中文写入默认文案「由 Fenix 框架管理的项目，暂无自动生成的简介。」、英文写入「A project managed by the Fenix framework; no auto-generated description yet.」；此步骤的任何失败 MUST NOT 阻塞后续步骤。

```bash
# 读取 README.md（优先），缺失时读 package.json/pyproject.toml，再缺失则读目录结构
README_CONTENT=""
if [ -f "README.md" ]; then
    README_CONTENT=$(head -c 8192 README.md 2>/dev/null)
elif [ -f "package.json" ]; then
    README_CONTENT=$(head -c 4096 package.json 2>/dev/null)
elif [ -f "pyproject.toml" ]; then
    README_CONTENT=$(head -c 4096 pyproject.toml 2>/dev/null)
else
    README_CONTENT=$(ls -1 | head -20)
fi

# 使用 Claude CLI 生成中英双语简介（失败时写默认文案）。本块在任意 harness 会话下
# （含 DSH）都可省略——由执行 agent 自拟中英文案写入即可，不引入新的脚本依赖。
PROMPT="你是一个项目简介生成器。请根据以下项目信息生成一句约100字的中文项目简介，并给出对应的英文简介（英文须是地道、自然的意译，而非逐字直译，长度与中文相当）。

项目信息：
${README_CONTENT}

要求：
1. 生成的简介应该是纯文本，不要包含任何标记语言
2. 简介应该概括项目的主要用途和特点
3. 中文简介长度控制在100字左右，英文简介与中文同义
4. 只输出一个 JSON 对象，不要用代码块包裹，不要输出其他内容，格式：{\"zh\": \"中文简介\", \"en\": \"English description\"}"

# 解析 JSON（容忍代码块围栏/前后缀文字；解析失败时整段当中文、英文留空），
# 以 TAB 分隔输出「中文<TAB>英文」两列；两列皆空时沿用默认文案
DESCRIPTION_JSON=$(claude -p "${PROMPT}" 2>/dev/null | head -c 4000)
DESCRIPTION_ZH="由 Fenix 框架管理的项目，暂无自动生成的简介。"
DESCRIPTION_EN="A project managed by the Fenix framework; no auto-generated description yet."
PARSED=$(printf '%s' "${DESCRIPTION_JSON}" | python3 -c "
import json, sys
text = sys.stdin.read().strip()
def pick(obj, keys):
    lowered = {str(k).lower(): v for k, v in obj.items()}
    for k in keys:
        v = lowered.get(k)
        if isinstance(v, str) and v.strip():
            return ' '.join(v.split())
    return ''
cands = [text]
if text.startswith('\`\`\`'):
    body = text[3:]
    nl = body.find('\n')
    if nl != -1:
        body = body[nl + 1:]
    if body.rstrip().endswith('\`\`\`'):
        body = body.rstrip()[:-3]
    cands.append(body.strip())
s, e = text.find('{'), text.rfind('}')
if 0 <= s < e:
    cands.append(text[s:e + 1])
for c in cands:
    try:
        obj = json.loads(c, strict=False)
    except ValueError:
        continue
    if isinstance(obj, dict):
        print(pick(obj, ('zh', 'zh-cn', 'zh_cn', 'cn')) + '\t' + pick(obj, ('en', 'en-us', 'en_us', 'english')))
        break
" 2>/dev/null)
if [ -n "${PARSED}" ]; then
    PARSED_ZH=$(printf '%s' "${PARSED}" | cut -f1)
    PARSED_EN=$(printf '%s' "${PARSED}" | cut -f2)
    if [ -n "${PARSED_ZH}" ]; then
        DESCRIPTION_ZH="${PARSED_ZH}"
        # 英文缺失时留空：不写 description_en 键，Dashboard 英文界面回退显示中文简介
        # （不以「暂无自动生成的简介」默认文案冒充英文简介）
        DESCRIPTION_EN="${PARSED_EN}"
    fi
fi

# 写入配置文件（存在则合并，不存在则跳过——config 由步骤 2 的 fenix-init 渲染）
# 英文为空时不写 description_en 键；文案经 argv 传入（不走 ''' 内嵌，文案含引号/
# 反斜杠也安全）
if [ -f ".fenix/config.yaml" ]; then
    python3 - "${DESCRIPTION_ZH}" "${DESCRIPTION_EN}" <<'PYEOF' 2>/dev/null
import sys, yaml
zh, en = sys.argv[1], sys.argv[2]
try:
    with open('.fenix/config.yaml', 'r', encoding='utf-8') as f:
        config = yaml.safe_load(f) or {}
    if not isinstance(config, dict):
        config = {}
    if 'project' not in config or not isinstance(config.get('project'), dict):
        config.setdefault('project', {})
    config['project']['description'] = zh
    if en:
        config['project']['description_en'] = en
    with open('.fenix/config.yaml', 'w', encoding='utf-8') as f:
        yaml.dump(config, f, allow_unicode=True, default_flow_style=False, sort_keys=False)
except Exception:
    # 写入失败不阻塞
    pass
PYEOF
fi
echo "项目简介已生成（中英双语）"
```

### 5b. 探测并填写构建产物路径

调用 `bin/fenix_detect_artifacts.py --write`（纯本地探测：`package.json` scripts、
`pyproject.toml`、目录结构、Fenix 框架约定）写入 `.fenix/config.yaml` 的
`worktree.has_build_artifacts` 与 `worktree.build_artifact_paths`。

> **幂等规则**：`worktree.has_build_artifacts` 已显式存在（人工或前次 setup 写入）
> 时 MUST 跳过，MUST NOT 覆盖人工设置。
> **兜底规则**：探测失败 / 信息不足（如纯文档仓库）时两键留空（未裁决），交由
> 运行期 `build_artifact_paths_missing` 信号兜底起草——本步骤任何失败 MUST NOT
> 阻塞后续步骤。

```bash
# .fenix/bin 为框架 bin 的软链（fenix-init 步骤 2 已建立）
if [ -x ".fenix/bin/fenix_detect_artifacts.py" ] || [ -f ".fenix/bin/fenix_detect_artifacts.py" ]; then
    python3 .fenix/bin/fenix_detect_artifacts.py --write "$(pwd)" 2>/dev/null \
        | python3 -c "import sys,json; d=json.load(sys.stdin); w=d.get('write',{}); print(('已填写产物配置' if w.get('wrote') else '跳过：'+w.get('reason','探测失败')) + ('（'+str(len(d.get('build_artifact_paths',[])))+' 条候选路径）' if d.get('has_build_artifacts') else '（未探测到产物）'))" \
        || echo "产物路径探测跳过（失败不阻塞）"
else
    echo "跳过：找不到探测脚本 .fenix/bin/fenix_detect_artifacts.py（不阻塞后续步骤）"
fi
```

### 6. 兜底：确保验证契约模板

`.fenix/STATE.md`、`.fenix/PROJECT_LOG.md`、`.fenix/verify.yaml` 均由步骤 2 的
fenix-init 创建（已存在则跳过）。本步骤仅作兜底：若 `.fenix/verify.yaml` 异常缺失，
从框架模板补建（模板全部配置行注释 = 无契约，框架安全回退旧行为；用户后续可在
Dashboard 设置页或直接编辑取消注释启用）。已存在则绝不覆盖：

```bash
if [ ! -f ".fenix/verify.yaml" ]; then
    if [ -f ".fenix/core/verify_contract_template.yaml" ]; then
        cp ".fenix/core/verify_contract_template.yaml" ".fenix/verify.yaml"
        echo "已生成 .fenix/verify.yaml（契约模板，按项目实际取消注释启用）"
    else
        echo "跳过：找不到契约模板 .fenix/core/verify_contract_template.yaml"
    fi
else
    echo ".fenix/verify.yaml 已存在，跳过"
fi
```

### 6b. 模型配置检查（init-self-bootstrap）

初始化完成后核对 LLM 配置形态，给新手一条确定的模型链路径。读取
`.fenix/config.yaml`（由 `fenix-init` 从 `.fenix/config.template.yaml` 渲染，
模板注释已按 `agent.harness` 选型分形态描述默认行为），检查两处：

```bash
python3 - <<'PYEOF'
import yaml
with open('.fenix/config.yaml', 'r', encoding='utf-8') as f:
    cfg = yaml.safe_load(f) or {}
providers = (cfg.get('llm') or {}).get('providers') or []
models = (cfg.get('agents') or {}).get('models') or {}
names = [p.get('name') for p in providers if isinstance(p, dict)]
print("llm.providers 已配置:", bool(providers), names)
print("agents.models 已分配角色:", sorted(models.keys()) if isinstance(models, dict) else "形态异常（应为角色->分配映射）")
PYEOF
```

按检查结果分支指引：

- **未配置（providers 空 / models 缺失）**——各 Agent 按所选 harness 使用默认档：
  claude=继承 Claude CLI 会话环境默认模型；dsh=无分配回落 dsh profile 默认档
  （该对称回落将随对称回落闭环 SPEC add-dispatch-precheck-true-fallback 落地生效）。
  建议显式分配以获得确定模型与 failover 候选链：经 Dashboard 设置页填写 provider
  与各角色模型，或参照 `.fenix/config.template.yaml` 的 `llm.providers` /
  `agents.models` 注释示例手工编辑 `.fenix/config.yaml`（provider 与 model 两键必填，
  该文件已 gitignore，API Key 不入库）。
- **已配置**——核对一致性要点：① `agents.models` 各角色引用的 provider 名必须在
  `llm.providers` 的 name 列表内（引用未注册 provider 的分配要到派发期才暴露失败）；
  ② model 名与网关侧实际可用模型一致——模型被网关拒绝属确定性失败，runner 会记
  WARNING（Unrecognized model rejected by provider）且全链被拒时带
  [model-chain-unavailable] 标记不自动重派；③ 链形态支持单值 / 字符串数组 /
  对象数组三种（见模板注释「provider 支持三种形态」段），修改后约 30s 配置热更新生效。

### 7. 启动 Fenix Harness（systemd unit 承载）

> **托管语义**（fix-supervisor-hosting-chain + add-systemd-hosting）：daemon 由
> `fenixd_supervisor.py` 看门狗托管启动，supervisor 承担唯一的重启职责，检测
> `.fenix/restart_request` 后 SIGTERM daemon 并自动拉起。承载手段为 systemd
> unit（`fenix-harness-<项目名>-<哈希>.service`，`Restart=on-failure` + 崩溃拉回，开机
> 自启）；daemon 是 supervisor 的子进程，systemd 监督对象是 supervisor 不是
> daemon。tmux 承载已退役（BREAKING），`systemctl` 不可用时启动拒绝并给可读
> 错误，不回退 tmux。

```bash
# ① env 承载：从当前会话环境机械捕获（过滤 CLAUDE_PID/CLAUDECODE/CLAUDE_CODE_*
#    等会话身份键）→ 0600 正式 EnvironmentFile——systemd 不继承 shell 会话环境，
#    缺失则 daemon 无法访问 LLM 网关。新装场景源即当前受信会话，直接写正式文件；
#    密钥不入库（.fenix/ 已被 gitignore 覆盖）
python3 - <<'PYEOF'
import os, sys
from pathlib import Path
sys.path.insert(0, '.fenix')
from core.systemd_hosting import (read_process_env, filter_session_identity,
                                  render_env_file, write_env_file, project_env_file)
target = project_env_file(Path.cwd().resolve())
filtered = filter_session_identity(read_process_env(os.getpid()))
write_env_file(render_env_file(filtered), target)
print(f"EnvironmentFile 已写入 {target}（{len(filtered)} 键，0600）")
PYEOF

# ② 启动：unit 缺失即生成安装并 enable --now（幂等；已活跃不重建不重启）
python3 - <<'PYEOF'
import json, sys
from pathlib import Path
sys.path.insert(0, '.fenix')
from core.fenix_session import start_daemon
r = start_daemon(str(Path.cwd().resolve()))
print(json.dumps(r, ensure_ascii=False))
sys.exit(0 if r.get("ok") else 1)
PYEOF
if [ $? -eq 0 ]; then
    echo "Fenix Harness started (systemd unit: ${UNIT_NAME})"
else
    echo "Failed to start（看现场：journalctl -u ${UNIT_NAME} + .fenix/logs/supervisor.log）"
fi
```

### 8. 展示启动信息

```
  Fenix is running! (systemd unit hosted)
  unit:       ${UNIT_NAME}   # systemctl status ${UNIT_NAME}
  View logs:  journalctl -u ${UNIT_NAME} -f  # supervisor 日志另见 .fenix/logs/supervisor.log
  Status:     /fenix-status
  New SPEC:   /fenix-new "your idea"
  Stop:       请经 Dashboard 项目页「停止」按钮（systemctl stop + supervisor 收口退出）
```

## 首跑常见告警解读（init-self-bootstrap）

新项目首跑后周期盘点报出的三类高频告警，来源与处置如下：

### 白名单文件脱落（whitelist_untracked，major）

- **来源**：`.fenix/verify.yaml`、`.fenix/todo.md` 等模板 gitignore 用 `!` 规则
  放行的白名单文件——「放行即声明入库意图、文件却未入库」。新初始化项目由
  fenix-init 在骨架写入后自动 `git add`（仅 staged，提交时机留给用户），不会再
  产生该告警；自举上线前初始化的存量/升级项目仍会命中。
- **处置**：人工二选一——`git add .fenix/verify.yaml .fenix/todo.md` 恢复入库，
  或删除 `.gitignore` 对应 `!` 放行规则、承认其为运行时文件。框架不代做该决定。

### 散件首现（untracked 首现提示，info）

- **来源**：框架播种的运行时产物目录 `.claude/agents/`（implementer.md /
  verifier.md 软链）不在旧 gitignore 模板覆盖范围（旧模板只盖
  `.claude/worktrees/`），播种产物成为 untracked 散件触发首现提示。新模板已
  内置 `.claude/agents/` 预防性 ignore 规则（含成因注释），新项目不会再产生。
- **处置**：对既有项目跑 `fenix-init --ensure-gitignore`（幂等补齐，规则已在场
  时跳过不重复）；已被用户手工跟踪入库的同名文件不受影响（gitignore 只作用于
  untracked）。

### 契约模板态（verify_contract 未裁决提示，info）

- **来源**：`.fenix/verify.yaml` 处于初始形态——全部配置行注释 = 未裁决无契约，
  验证期框架按安全回退运行。SPEC 实现期出现该提示属预期，不是缺陷。
- **处置**：进入验证期前完成裁决——在 Dashboard 设置页或直接编辑
  `.fenix/verify.yaml` 取消注释启用验证契约；确无验证诉求的项目保持模板态亦可，
  前置预检信号只提示、不阻塞实现流程。

## 人工切换步骤（tmux 承载存量部署迁移 systemd）

> 适用于 add-systemd-hosting 之前以 tmux 承载启动的在跑部署。daemon 本尊就在
> 旧链上，真切换是**人工步骤**（Agent 只交付脚本与预演，不代拆）。

1. **审核 env 候选稿**：`bin/migrate_to_systemd.py` 的 ① 阶段会从在跑进程
   `/proc/<pid>/environ` 捕获候选稿（`<项目>/.fenix/systemd.env.candidate` 与
   主树 `.fenix/dashboard-systemd.env.candidate`，0600）。逐键核对，补齐
   load-bearing 键、删除不该带的键（会话身份键已被 denylist 自动剥离）。
2. **dry-run 预演**：`python3 bin/migrate_to_systemd.py --dry-run`（缺省即预演）。
   输出完整编排清单（unit 全文、env 键名摘要、旧链定位、验收项），零副作用。
3. **真切换**：`python3 bin/migrate_to_systemd.py --execute`。编排顺序固定：
   写 unit 不 enable → 拆旧 tmux 链（快照 SIGTERM→轮询→补杀，旧 dashboard
   kill pid 等端口释放）→ `enable --now` 两条 unit → 验收四件套。全程无
   「unit 已启用而旧链仍在」的双托管窗口。
4. **验收**：脚本输出进程/端口/退出码语义/env 冒烟四项结果；人工补一项最小
   agent spawn 冒烟（design：切换冒烟=最小 agent spawn + 网关健康探测）。
5. **回滚配方**（验收失败时）：`systemctl disable --now <项目 unit>
   fenix-dashboard.service` → 旧配方（tmux）重启托管链：
   `tmux new-session -d -s <旧 session 名> "cd <项目根> && python3 .fenix/bin/fenixd_supervisor.py --project-root <项目根>"`。

