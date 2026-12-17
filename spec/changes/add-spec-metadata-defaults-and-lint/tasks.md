## Deliverables

```yaml
- path: core/spec_gen.py
  kind: modify
- path: core/pm_engine/promotion.py
  kind: modify
- path: scripts/backfill_spec_title_en.py
  kind: modify
- path: tests/test_backfill_spec_title_en.py
  kind: modify
- path: tests/test_spec_level_locale.py
  kind: modify
- path: skills/fenix-new/SKILL.md
  kind: modify
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md
  kind: modify
```

## 1. 脚手架默认值

- [ ] 1.1 `core/spec_gen.py::new_change` 写 `.spec.yaml` 时在 `created` 行后追加 `locale: <project_locale(project_root)>`；`project_locale` 从 `core.i18n` 局部导入（与 `spec_locale` 同款防环写法），导入或解析失败回退 `zh`。
- [ ] 1.2 `skills/fenix-new/SKILL.md` §3.1.5 改写：脚手架已默认写入 `locale: <项目 locale>`，以其他语言起草时改写该行；`--modify --locale` 语义不变；§5 提交前检查清单同步。

## 2. 缺失告警

- [ ] 2.1 `core/pm_engine/promotion.py::_lint_title_dir`：`locale` 缺失时记一条 warning（与 `title_en` 缺失告警并列，不计 violations、不阻塞）；取值非法仍走 SPEC-C 的违规分支。

## 3. 回填脚本

- [ ] 3.1 `scripts/backfill_spec_title_en.py`：默认根改为 `--root` > 当前目录（其下存在 `spec/changes/`）> 脚本所在仓库；回退到脚本所在仓库时在 stderr 打印提示。
- [ ] 3.2 新增 `report` 子命令：经 `core.dashboard.registry.Registry().list_projects()` 遍历注册项目，对每个项目列出缺少 `title_en` 或 `locale` 的活跃 SPEC（项目名、SPEC 名、缺失字段）；路径不可读的项目按"无法检查"提示并继续；任一缺失退出码 1，全部齐备退出码 0。只读，不写文件。
- [ ] 3.3 `tests/test_backfill_spec_title_en.py` 补：在含 `spec/changes/` 的临时目录下默认根为该目录、无 `spec/changes/` 时回退并提示、`--root` 优先、`report` 的缺失/齐备两种退出码与不可读项目的跳过。

## 4. 测试与文档

- [ ] 4.1 `tests/test_spec_level_locale.py` 补：`new_change` 在无 `general.locale` 与 `general.locale: en` 两种项目下写出的 `locale` 行；lint 对缺失 `locale` 告警且通过、对非法取值违规。
- [ ] 4.2 `docs/help/guides/08-dashboard.md` 的 `.spec.yaml` 字段说明补充：`locale` 由脚手架默认写入项目 locale、缺失时晋升日志告警；回填脚本 `report` 的用法。
- [ ] 4.3 `spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md` 增加：脚手架默认写 `locale`、缺失告警、回填脚本根解析与 `report` 子命令；`rev` 加 1，溯源段追加一行引用本 SPEC。
