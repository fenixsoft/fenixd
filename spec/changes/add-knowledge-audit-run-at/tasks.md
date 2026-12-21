## Deliverables

```yaml
- path: core/config.py
  kind: modify
- path: core/knowledge_audit.py
  kind: modify
- path: .fenix/config.template.yaml
  kind: modify
- path: tests/test_knowledge_audit_run_at.py
  kind: new
- path: docs/help/reference/09-config.md
  kind: modify
- path: docs/help/en/reference/09-config.md
  kind: modify
- path: spec/knowledge/domains/knowledge-atlas/knowledge-audit.md
  kind: modify
```

## 1. 配置键与时点门

- [ ] 1.1 `core/config.py`：`get_knowledge_lane_config` 段增 `audit_run_at`（字符串 HH:MM，经 `_HHMM_RE` 校验；缺省 `"04:00"`；非字符串 / 格式非法回退缺省并经 `_warn_reader_once` 留痕，不抛）；`.fenix/config.template.yaml` 的 `knowledge` 段在 `audit_enabled` 注释后增 `# audit_run_at: "04:00"` 说明（缺省、非法回退、与自省 / 审查时点错开的意图）
- [ ] 1.2 `core/knowledge_audit.py`：`knowledge_daily_check` 体检段入口在 `state.get("last_audit_date") != today` 之后增时点门——读 `cfg["audit_run_at"]`，比较本地 `time.strftime("%H:%M")` 与生效时点（字符串同格式字典序即时间序）；未到点直接跳过体检段（不落日戳、不留错误日志，DEBUG/INFO 一条「未到审计时点」可选），仲裁消费段位置不变

## 2. 测试

- [ ] 2.1 `tests/test_knowledge_audit_run_at.py`：配置读取（缺省 04:00、显式值、非法回退 + 留痕）；时点门（00:01 未到点跳过且不落日戳、04:02 执行并落日戳、同日 04:07 不重复、显式 01:30 生效、`audit_enabled=false` 零动作）；仲裁消费段不受时点门影响

## 3. 文档与知识页（按 /fenix-docs 开工）

- [ ] 3.1 `docs/help/reference/09-config.md` + `docs/help/en/reference/09-config.md`：`knowledge` 段增 `audit_run_at`（缺省 04:00、与自省 / 代码审查时点错开、非法回退），中英同批；随后按 /fenix-docs 交付清单再生成 llms.txt 与 manifest.json 并跑 docs-lint
- [ ] 3.2 `spec/knowledge/domains/knowledge-atlas/knowledge-audit.md`：增「触发时点」规则（时点门与自然日防重叠加、未到点不落日戳、仲裁消费不受影响）与溯源
