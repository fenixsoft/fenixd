## Context

- `core/spec_gen.py::new_change(project_root, name)` 是 SPEC 脚手架的唯一写入点，当前写 `schema` / `created` 两行；`mode` / `title` / `title_en` / `locale` 由 fenix-new 技能在脚手架之后追加。`bin/fenix_spec.py` 部署到各项目 `.fenix/bin/` 时 `PROJECT_ROOT` 三级上溯正好是项目根，`--project` 可显式指定。
- 晋升 lint（`core/pm_engine/promotion.py`）两支并列由晋升主流程调用：`_lint_title_dir` 管 `title` 必填违规与 `title_en` 缺失 `lg.warning` 不拦截（SPEC-A，title 通过分支内告警）；`locale` 取值校验是独立函数 `_lint_locale`（add-spec-level-locale-override 2.1）——取值非法违规（SPEC-C），缺失无任何提示。
- SPEC-B 脚本 `scripts/backfill_spec_title_en.py`：`DEFAULT_ROOT = Path(__file__).resolve().parent.parent`，`--root` 可覆盖；`list` / `set` / `verify` 三个子命令。Dashboard 注册表 `core.dashboard.registry.Registry().list_projects()` 返回 `name` / `path`。
- 跨仓库回填不受 worktree 隔离之外的任何机制保护，实现 agent 在 Fenix Harness worktree 内不应向其它仓库主树提交。

## Goals / Non-Goals

**Goals**

- G1：新建 SPEC 的 `.spec.yaml` 默认带 `locale`，常见情形零依赖 agent。
- G2：`locale` 缺失与 `title_en` 缺失同样在晋升日志可见。
- G3：回填脚本在任意项目目录下都作用于该项目，并能跨项目报告缺失。

**Non-Goals**

- 不把 `title_en` / `locale` 缺失升级为违规（零迁移承诺不变）。
- 不在 Dashboard 增加"元数据不完整"的展示。
- 不由实现 agent 向其它仓库写入或提交。

## Decisions

- **D1 默认值在脚手架写入，不在技能里写。** 技能文本是给 LLM 读的软约束，脚手架是机械写入；`new_change` 已经持有 `project_root`，直接调 `core.i18n.project_locale(project_root)` 即可（局部导入防环，与 `spec_locale` 同款）。fenix-new 技能 §3.1.5 改为"脚手架已写入 `locale`，以其他语言起草时改写该行"，`--modify --locale` 语义不变。
- **D2 告警加在 `_lint_title_dir` 的 title_en 告警并列处。** `_lint_title_dir` 的 title 通过分支已产出 `title_en` 缺失告警，`locale` 缺失告警在同一分支并列产出：缺失 `locale` 与缺失 `title_en` 各记一条 warning，文案并列，便于 grep；不计 violations。title 缺失走违规 return 的 SPEC 不重复告警 locale（违规本身已拦截晋升）；取值非法违规仍由 `_lint_locale` 承担，本 SPEC 不动它。
- **D3 根解析顺序：`--root` > 含 `spec/changes/` 的当前目录 > 脚本所在仓库。** 回退时在 stderr 打印解析到的根，避免再次出现"在别的项目下运行却作用于 Fenix Harness"的静默错误。
- **D4 `report` 只读。** 遍历注册表，对每个项目复用 `list` 的枚举口径，输出 `项目名  SPEC 名  缺失字段`，并以退出码表达是否有缺失；不写任何文件。注册表经 `Registry()` 无参构造取用户级 `~/.config/fenix-harness/dashboard.yaml`（与 cwd 无关，`core/evolution.py`、`core/self_update_apply.py` 同款先例）。`report` 是本脚本首个 import `core` 的子命令，与 docstring「独立运行，不 import core 包」声明冲突：仅在 report 分支先把脚本所在仓库根注入 `sys.path` 再局部 import `core.dashboard.registry`，import 失败退出非 0 并提示；docstring 同步改写为「list/set/verify 独立运行（仅依赖 PyYAML），report 依赖脚本所在仓库的 core 包」。
- **D5 跨仓库回填由主会话执行。** 23 个 `.spec.yaml` 的英文标题由主会话读 proposal 拟定、用脚本 `--root` 写入、在各仓库分别提交；本 SPEC 只提供工具。

## Risks / Trade-offs

- **脚手架写入的 `locale` 与实际起草语言不一致**：脚手架写项目 locale，起草 agent 用其他语言时必须改写；若忘改，产物语言与 SPEC 语言不一致，与 SPEC-C 之前相比没有变差（此前是完全缺失），且 `report` / lint 告警能暴露 `title_en` 缺失，间接提示。
- **`report` 遍历注册表时的权限与性能**：注册项目路径不可读时按"无法检查"跳过并提示，不抛错；项目数量级为个位数到十位数，无性能风险。
- **部署副本同步**：`new_change` 在 `core/`，各项目的 `core/` 由 self_update 统一下发；`.fenix/bin/fenix_spec.py` 调用的是 `core.spec_gen.new_change`，无需单独同步。
