# 集成验证冒烟轮的 agent 阶段耗时构成与工位消费姿势

## 背景

`evo-code-fix-wave-precommit-gate` 的集成验证轮（交付物冒烟，2 个场景）在
2026-12-11 前后实测：round 28 整轮 40.0 分钟（启动 14.8 分钟 + agent 阶段
25.1 分钟）；启动改为金盘 overlay 后的 round 34，`playgroup create` 只需
11.3 秒，整轮仍是 40.9 分钟（agent 阶段约 40 分钟）。两轮里真正的验证内容
（pytest 实跑、契约冒烟脚本）合计不足 1 分钟。本条记录耗时构成、工位会话
语义的实测事实，以及由此定下的轮次提示词契约与台账字段。

## 结论

### 耗时构成（当前事实）

- 冒烟轮 agent 阶段的时间大头是脚手架而非验证内容，四类来源：读规则/先例
  与环境侦察；每轮自建投递通道（宿主 HTTP 服务 + 工位 `Invoke-WebRequest`）；
  在无 Python/git 的裸工位上从公网下载 Python embeddable 与 wheels 并离线安装
  （依赖缺失、引号与转义层层试错）；对付「可见窗口」要求。
- agent 会话是「小步多轮」形态：round 28 为 76 次工具调用、模型往返中位
  11.3 秒，模型等待合计 16.6 分钟；round 34 为 107 次、中位 7.2 秒、合计
  16.5 分钟。轮数多的根因是上述脚手架需要现场试错。
- 观察者在 VNC 上「长时间看不到任何动作」是结构性的：SSH 后台命令不出现在
  桌面，宿主侧准备阶段工位上完全没有命令。

### 工位会话语义（真机实测事实）

- `exec` 经 Windows OpenSSH 服务执行，远端 shell 在 **Session 0**；自动登录
  用户的交互桌面（explorer，VNC 所见）在 **Session 1**。
- 在 SSH 会话里 `Start-Process` 起的子进程同样在 Session 0——VNC 桌面上
  不可见；且 SSH 会话一结束，其中起的子进程即被杀。
- 经计划任务（`schtasks /Create … /SC ONCE` + `/Run`，缺省交互主体）起的进程
  落在 Session 1，启动它的 SSH 会话结束后仍存活，VNC 控制台截图可见。
- cua-driver 当前工具清单（`drive <端点> -- tools/list`）没有 `screenshot`
  类工具；`--allow-visual` 放行只在驱动提供视觉类工具时才有意义。

### 轮次提示词契约（当前生效，`core/integration_verify.py::build_round_prompt`）

- 投递、运行时、可见执行各走一条产品化命令；命令缺失（旧版 playgroup）时
  脚本改经 `exec` 同步执行，投递与运行时退回最小替代路径并在判词 note 留痕
  （车道对 playgroup 保持零硬依赖）：
  - 文件投递 `playgroup push <端点> --local <宿主文件> --remote C:/<路径>`
    （带 sha256 校验；仓库内容先 `git archive` 成 tar 再 push，工位侧 `tar -xf`）；
  - Python 运行时 `playgroup kit install <端点>`（幂等，装于
    `C:/playgroup/py/python.exe`，含 pytest / pytest-timeout / PyYAML）；
  - 桌面可见执行 `playgroup run-visible <端点> --script <宿主 .ps1>`
    （同步返回输出与退出码）。
- 新命令可用时 MUST NOT：自建 HTTP 服务投递文件、经 exec 内联传文件内容、
  从公网下载运行时。任何情况下 MUST NOT：用 `Start-Process` 拉窗口；
  `-Wait`、后台轮询或无上限等待（更长的步骤先显式调大 `--timeout`）。
- 判词 `ts` 取实际时钟（`date -u +%Y-%m-%dT%H:%M:%SZ`），不估算。
- `skills/fenix-playgroup/SKILL.md` 是已知坑的承载面：`--timeout` 放在端点名
  之前、路径用正斜杠、不嵌套 `powershell -Command`、SSH 进程的 Session 0
  语义、等待须同步有上限、`PYTHONUTF8=1`、传输只走 `push`。

### 台账字段（当前生效）

- 轮次台账含 `verdict_received_at` 字段（`{<场景序号>: iso8601}`）：车道首次
  见到某场景判词的时刻，由会话期间的看门狗线程加收尾补扫写入，只增不改，
  终态轮不再写；精度约为看门狗轮询间隔（5 秒），看门狗中途退出后到达的
  判词以会话结束时刻打戳（只作上界）。agent 自填的判词 `ts` 不可信（round 28
  场景 1 自填值比实际晚 25 分钟），逐场景耗时以本字段为准。

### VNC 可见性口径（当前生效）

- 观察者（dashboard 内嵌 VNC）只看得到交互会话（Session 1）里的窗口；exec、push
  与不带 `--visible` 的 kit install 都是后台执行，桌面上不显示。
- 轮次提示词要求：`kit install <端点> --visible`（安装过程进可见窗口，窗口保留）；
  工位侧的实质步骤（仓库包解压、冒烟脚本、测试运行）写成脚本经
  `run-visible <端点> --script <宿主 .ps1> --keep` 执行，窗口留到轮次结束。
- 轮次开始时（工位创建完成、agent 会话启动之前），车道在工位桌面留一个「集成验证
  round N 已开始」的说明窗口（`show_round_banner`，经 `run-visible --keep`）：交代
  SPEC 并说明头一两分钟桌面无动作属正常。纯观测面，命令缺失或失败不影响轮次。
- run-visible 的包装脚本把全部输出流合并落盘：Windows PowerShell 5.1 下，脚本内
  设了 `$ErrorActionPreference = 'Stop'` 时原生命令写 stderr 会被当成终止错误
  （kit 安装脚本真机实证：pip 的一条 WARNING 把安装打断）。kit 的可见安装因此
  经子进程 `powershell -File` 调用安装脚本；agent 自写脚本不要设 Stop，或把会写
  stderr 的原生命令放进子进程。
- 轮次 passed 不代表容器已回收：销毁失败只记 warning、轮次照常落终态，容器留给
  重试或按龄 prune。playgroup 项目模式 `compose down`（销毁与 prune）的插值环境
  按 `compose/iv-round.yml` 的必填变量动态补齐；编排文件与销毁环境脱节会让销毁
  100% 失败（round 37 实证：轮次通过后容器仍在运行）。

### 历史事实（已不再触发，留作依据）

- 卷播种模式下，两份整盘拷贝并发时各自速率从约 186 MB/s 跌到约 20 MB/s
  （单份 147–186 MB/s）；轮次工位已改为金盘 overlay，不再发生整盘拷贝。

## 证据

- 轮次台账：`.fenix/iv/evo-code-fix-wave-precommit-gate/28.json`（40.0 分钟）、
  `34.json`（40.9 分钟；`phase_at` 显示 create 11.3 秒）、`35.json`（用户终止）。
- agent 会话转录：round 28
  `~/.claude/projects/-mnt-docker-nvme-root-fenixd/82e01011-9288-48ba-bfaf-23af707244fe.jsonl`、
  round 34 `…/99a96bd5-2a60-49dc-b7b4-45f0f181d6c1.jsonl`。round 34 含三段
  `until grep 完成标记; do sleep` 前台死等（600s + 420s + 240s），等的是已被
  杀死的窗口进程不会再写的标记。
- 工位操作留痕：`~/.fenix-playgroup/logs/iv-evo-code-fix-wave-precommit-gate-{28,34}.jsonl`。
- 会话语义探针（fenixd-playgroup，一次性工位 `probe-session`，2026-12-11）：
  SSH shell `session=0`、explorer `session=1`；`Start-Process` 子进程
  `pid=7988 session=0` 且会话结束后消失；计划任务进程 `pid=3888 session=1`
  存活，控制台截图 `.history/session-probe/shotC.png`（QEMU HMP screendump）
  可见窗口内容。
- 契约测试：`tests/test_integration_verify_prompt_contract.py`（提示词文本
  契约）、`tests/test_integration_verify.py::TestVerdictReceiptTimestamps`
  （接收时刻）。
- 可见性与销毁：round 37 台账 `.fenix/iv/evo-code-fix-wave-precommit-gate/37.json`
  与工位留痕 `~/.fenix-playgroup/logs/iv-evo-code-fix-wave-precommit-gate-37.jsonl`
  （前 151 秒无可见窗口；销毁 `connect_fail`）；可见安装窗口的控制台截图见
  fenixd-playgroup 仓 `.history/session-probe/`。
- 待折叠能力页：`domains/workstation-integration/playgroup-skill.md`（CLI
  消费面与已知坑）、`domains/workstation-integration/integration-verify.md`
  （agent 执行输入面与 `verdict_received_at` 台账字段）。
