# integration-verify — 集成验证车道核心

SPEC 生命周期内的真实工位集成验证：立项声明、机械验证后自动追加、done SPEC 手动触发、每轮独占容器、agent 车道场景执行与留痕、探测承接与缺席降级。需求原话见本 SPEC `request.md`；解耦红线（fenix 核心对 playgroup 零硬依赖）继续生效。

## ADDED Requirements

### Requirement: 立项声明属性与校验
SPEC MAY 通过 `.spec.yaml` 声明 `integration_verify: true` 申请集成验证；未声明或声明为 false 的 SPEC 车道行为与现状完全一致（机械验证通过即终态候选）。声明值 MUST 经 schema/lint 校验（仅接受布尔），非法值 MUST 在 drafted→ready 提升预检中报错。

#### Scenario: 声明集成的 SPEC 走追加车道
- **WHEN** `.spec.yaml` 含 `integration_verify: true` 的 SPEC 机械验证全部通过
- **THEN** 系统自动发起集成验证轮，SPEC 进入集成验证阶段而非直接进入 done 判定

#### Scenario: 未声明 SPEC 行为零变化
- **WHEN** `.spec.yaml` 未声明 `integration_verify`
- **THEN** 验证通过后的流转、状态机路径与既有行为完全一致，不产生任何集成验证记录

#### Scenario: 非法声明值提升预检报错
- **WHEN** `.spec.yaml` 写入 `integration_verify: "yes"`（非布尔）
- **THEN** ready 提升预检输出声明校验错误，阻止提升

### Requirement: 机械验证后自动追加轮
声明集成验证的 SPEC MUST 在机械验证通过后自动进入集成验证阶段：发起集成验证轮，SPEC 状态迁移到 `integrating`；轮通过后 SPEC 恢复既有通过后流转，轮失败则 SPEC MUST NOT 进入 done，失败场景与判词回填验证记录并允许修复后重试。

#### Scenario: 轮通过后继续既有流转
- **WHEN** 集成验证轮全部场景判词 pass 且容器销毁完成
- **THEN** SPEC 离开 `integrating` 并按既有规则继续（done 判定/push 流程不受影响）

#### Scenario: 轮失败阻塞 done
- **WHEN** 集成验证轮存在 fail 判词场景
- **THEN** SPEC 迁移 `bug-found` 回退实现侧修复车道（修复后经重验重新进入 `integrating` 发起新一轮），时间轴与验证报告记录失败场景，done 在修复闭环期间不可达，直至某轮全部通过

### Requirement: done SPEC 手动触发一次性轮
已处于 done（含已 push）的 SPEC MUST 支持从 SPEC 详情页触发追加一次集成验证；触发产生的轮次为独立一次性轮，MUST NOT 改变该 SPEC 的既有 done 状态、结论与历史轮次记录，轮次结果仅作为追加记录呈现在时间轴。

#### Scenario: done SPEC 触发追加
- **WHEN** 用户对已 push 的 add-playgroup-integration 点击「触发集成验证」并确认
- **THEN** 系统发起 `iv-add-playground-integration-<n+1>` 轮，SPEC 状态保持 done，时间轴新增该轮节点

#### Scenario: 追加轮失败不影响既有结论
- **WHEN** done SPEC 的追加集成验证轮以 fail 终结
- **THEN** SPEC 仍为 done，失败仅记录在该轮次上，既有 done 判定与归档状态不变

### Requirement: 每轮独占容器编排
每个集成验证轮 MUST 独占一个 playgroup 容器工位（端点命名 `iv-<spec>-<轮次>` 形态），多 SPEC 的集成验证轮 MUST 能并行进行（各自容器互不共享、互不阻塞）；轮次终结（passed/failed/stopped）后系统 MUST 销毁该容器并从 registry 注销端点；车道对容器的全部操作仅经 playgroup CLI（list/create/destroy/exec/drive/describe）完成。

#### Scenario: 两 SPEC 并行集成验证
- **WHEN** SPEC-A 与 SPEC-B 的集成验证轮同时活跃
- **THEN** 两个容器同时存在，各自场景进度与日志互不串扰，任一轮失败不影响另一轮

#### Scenario: 轮结束容器销毁
- **WHEN** 集成验证轮进入终态（passed/failed/stopped）
- **THEN** 车道对该轮容器执行销毁并确认 registry 端点移除，泄漏容器在后续巡检中被标记清理

#### Scenario: 崩溃后孤儿容器收敛
- **WHEN** daemon 在轮活跃期重启，registry 中存在 `iv-` 前缀孤儿端点
- **THEN** 车道将孤儿端点标记为废弃并销毁，不将其误分配给新轮

### Requirement: agent 车道场景执行与留痕
集成验证轮 MUST 由 LLM agent 车道执行：agent 会话持有轮次工位与集成场景清单，逐项实际操作 Windows（CLI 命令与桌面 drive 操作）完成验证；每场景 MUST 产出 pass/fail 判词、操作留痕（playgroup JSONL 事件）与必要截图（`--allow-visual` 时落 `.history`），进度实时写回轮次记录供 GUI 观察。场景清单 MUST 来自 SPEC 声明（tasks/design 内声明的集成场景），未声明清单的集成验证轮按 SPEC 交付物冒烟清单执行并在报告中注明来源。

#### Scenario: 场景逐项留痕
- **WHEN** agent 执行场景 2「桌面无障碍树读取」并判 pass
- **THEN** 轮次记录中场景 2 状态为 pass，JSONL 含对应 exec/drive 事件，时间轴节点进度同步为 2/N

#### Scenario: 场景失败即轮次失败候选
- **WHEN** agent 在场景 3 反复重试后仍无法完成
- **THEN** 场景 3 判 fail 并记录失败原因（如定位超时），轮次继续或按车道策略终止，判词与证据保留

### Requirement: 探测契约承接与缺席降级
集成验证车道 MUST 承接既有双面探测语义：`~/.fenix-playgroup/registry.json` 存在可解析且 `playgroup describe --json` 返回 `installed:true` 方视为工位可用；探测失败按未安装语义处理（有限超时、不重试风暴、不产生告警）。playgroup 缺席时，集成验证轮 MUST 标记为 infra 失败落账（注明"工位未安装"），MUST NOT 崩溃、MUST NOT 阻塞与集成验证无关的车道，fenix 核心对其余功能零影响。

#### Scenario: 工位缺席时轮次 infra 失败
- **WHEN** 在未安装 playgroup 的机器上触发集成验证轮
- **THEN** 轮次立即以 infra 失败落账（原因=工位未安装），不创建容器，核心与其余 SPEC 调度不受影响

#### Scenario: describe 超时按未安装处理
- **WHEN** `playgroup describe --json` 超过探测超时窗口未返回
- **THEN** 与 registry 缺失同语义处理，轮次 infra 失败，无重试风暴

### Requirement: 轮次状态与生命周期
集成验证轮 MUST 具备独立于 SPEC 状态的轮次生命周期：`running → passed | failed | stopped`，并记录轮次号、容器端点、触发来源（立项声明/done 追加/用户重发）、起止时间、场景进度与判词汇总；轮次记录 MUST 落入运行时间轴并可被 GUI 轮询查询。用户 MUST 能从 GUI 终止活跃轮（stopped，容器销毁）。立项声明 SPEC 的轮 stopped 后 SPEC MUST 停留 `integrating`、done 保持阻塞，MUST 支持重新发起新一轮（触发来源记「用户重发」）。

#### Scenario: 轮次全生命周期可查询
- **WHEN** 轮次从 running 迁移到 passed
- **THEN** 时间轴节点与轮次 API 均反映终态、耗时与判词汇总，容器已销毁

#### Scenario: 用户终止活跃轮
- **WHEN** 用户在弹窗点击「终止验证」确认
- **THEN** 轮次置 stopped，agent 车道会话被中断，容器销毁，时间轴记录终止时间与操作者；立项声明 SPEC 停留 `integrating` 且可从弹窗重新发起（终止非失败判词，不迁移 `bug-found`）
