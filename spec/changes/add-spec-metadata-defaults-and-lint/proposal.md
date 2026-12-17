## Why

SPEC-A 与 SPEC-C 把 `title_en`、`locale` 两个 `.spec.yaml` 字段的写入交给了起草 agent（fenix-new 技能 §3.1.4 / §3.1.5），框架只在取值非法时拦截，字段缺失为了零迁移视为合法。实际漏网已经发生：fenixd-website 项目的 `bilingual-help-docs-manifest` 全文英文起草，却既没有 `title_en` 也没有 `locale`，于是英文界面下标题回落中文、agent 产物按项目 `zh` 写成中文。规则都在，只是依赖 agent 自觉。

同类缺口还有一处：SPEC-B 的回填脚本 `scripts/backfill_spec_title_en.py` 默认按脚本所在仓库解析项目根，在其它项目目录下运行时对那个项目无效；其它注册项目（dsh-plugins 16、fenixd-playgroup 4、scheduling-showcase 3）的活跃 SPEC 至今没有英文标题。

## What Changes

- **脚手架默认写 `locale`**：`core/spec_gen.py::new_change` 创建 `.spec.yaml` 时追加 `locale: <项目 locale>`（经 `core.i18n.project_locale` 解析，缺省 `zh`）。项目与 SPEC 同语言的常见情形不再依赖起草 agent；用其他语言起草时改写该行即可。
- **缺失告警补齐**：晋升 lint 对缺失 `locale` 记一条告警（与 SPEC-A 的 `title_en` 缺失告警同款，不计 violations、不阻塞晋升），让漏字段至少在日志可见；取值非法仍为违规（SPEC-C）。
- **回填脚本按当前项目根解析**：默认根改为当前工作目录（其下存在 `spec/changes/` 时），否则回退脚本所在仓库并在 stderr 提示；`--root` 显式指定优先。新增 `report` 子命令遍历 Dashboard 注册的全部项目，只读列出各自缺少 `title_en` / `locale` 的活跃 SPEC，存在缺失时退出码 1。
- 其它三个仓库的 23 个 `.spec.yaml` 英文标题由主会话直接补齐并各自提交（worktree 隔离，实现 agent 不能在其它仓库主树提交），不作为本 SPEC 的任务。

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `locale-artifact-language`: 产出侧义务从"起草 agent 写入 `locale`"扩展为"脚手架默认写入，起草 agent 按需改写"；lint 对缺失 `locale` 告警。
- `spec-chinese-title`: 回填脚本的项目根解析规则与跨项目 `report` 子命令。

## Impact

- 脚手架：`core/spec_gen.py`（`new_change` 写入元数据处；`bin/fenix_spec.py` 与各项目 `.fenix/bin/` 部署副本经既有 self_update 同步，不单独改）。
- 晋升：`core/pm_engine/promotion.py`（`_lint_title_dir` 告警分支）。
- 脚本：`scripts/backfill_spec_title_en.py`、`tests/test_backfill_spec_title_en.py`。
- 测试：`tests/test_spec_level_locale.py` 补脚手架默认与 lint 告警用例。
- 文档与知识页：`docs/help/guides/08-dashboard.md`（`.spec.yaml` 字段说明）、`spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md`、`spec/knowledge/domains/agent-runtime/locale-artifact-language.md`（「产出侧写 locale」与「晋升 lint 只校验取值」两条规则随本 SPEC 改写）。
- 不改界面、不改 API、不改既有 SPEC 的字段语义；存量缺失字段仍不拦截。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/08-dashboard.md
knowledge_pages:
  - spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md
  - spec/knowledge/domains/agent-runtime/locale-artifact-language.md
no_impact: null
```
