## Deliverables

```yaml
- path: core/config.py
  kind: modify
- path: core/code_review.py
  kind: modify
- path: core/admin_monitor.py
  kind: modify
- path: core/dashboard/data/config_admin.py
  kind: modify
- path: core/dashboard/static/src/services/dashboard.ts
  kind: modify
- path: core/dashboard/static/src/pages/settings/components/QualityPanel.tsx
  kind: modify
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: .fenix/config.template.yaml
  kind: modify
- path: tests/test_review_full_cadence.py
  kind: new
- path: docs/help/reference/09-config.md
  kind: modify
- path: docs/help/en/reference/09-config.md
  kind: modify
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: docs/help/en/guides/08-dashboard.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/review-full-cadence.md
  kind: new
- path: spec/knowledge/domains/code-review-lane/_domain.md
  kind: modify
- path: spec/knowledge/domains/code-review-lane/code-review-agent.md
  kind: modify
- path: spec/knowledge/index.md
  kind: modify
```

## 1. 配置与水位

- [ ] 1.1 `core/config.py`：`get_code_review_config` 段增 `full_every_days`（int 或数字串，正整数原样、`0` 关闭；缺省 `7`；非法回退缺省并沿既有配置告警通道留痕）；`.fenix/config.template.yaml` 的 `admin.code_review` 注释段增该键说明（缺省 7、0 关闭、仅 scope=window 生效）
- [ ] 1.2 `core/code_review.py`：`save_code_review_state` 增可选参 `last_full_at`（ISO 串），写入 `last_full_run_at` 且不复位既有 `last_run_date` / `last_run_at`；`read_code_review_state` 原样透出；新增纯函数 `full_cadence_due(state, every_days, now=None) -> tuple[bool, int|None]`（缺失或本地日历日差 ≥ N 为到期，返回距上次全仓天数）

## 2. 检查点分流与水位推进

- [ ] 2.1 `core/admin_monitor.py`：`_collect_code_review_checkpoint_manifest(cr_cfg)` 在 `scope=window` 且 `full_every_days` 非 0 时调用 `full_cadence_due`；到期则本次按全仓档收集（等价于临时 `scope=full`），日志标注 `full_cadence_due=true, days_since_full=<n>`；未到期行为逐字节不变；`scope=full` 不判定
- [ ] 2.2 `core/admin_monitor.py`：scheduled / manual_full run 的 worker 在 run 返回后判定「全仓档 ∧ 覆盖完整」（`review_kind` 为 `manual_full`，或 `window_start is None` 且 result 未标 `coverage_partial` 且非 error；续审链以 `resume_of` 为空且核销解锁同一判定为准）→ 调 `save_code_review_state(..., last_full_at=<收尾时刻>)`；覆盖不完整 / error 不写

## 3. 设置页

- [ ] 3.1 `core/dashboard/data/config_admin.py`：`admin.code_review.full_every_days` 缺省登记、合并视图、校验（非正整数且非 0 拒绝）；`core/dashboard/static/src/services/dashboard.ts` 的 `code_review` 接口增 `full_every_days?: number`
- [ ] 3.2 `core/dashboard/static/src/pages/settings/components/QualityPanel.tsx` + locales：审查范围下拉下增「全仓兜底周期（天）」数字框（0 = 关闭），`scope=window` 时可编辑、`full` 时禁用并注明不适用；回填缺省 7，`handleSave` 序列化

## 4. 测试

- [ ] 4.1 `tests/test_review_full_cadence.py`：配置读取（缺省 7、0、正整数、非法回退 + 告警）；`full_cadence_due` 四态（缺失、差 6 天未到期、差 7 天到期、0 关闭恒不到期）；检查点分流（到期按全仓收集且日志含 `full_cadence_due`，未到期逐字节不变，scope=full 不判定）；水位推进（全仓完整写、早退续审补齐写、缺口未收敛不写、error 不写、manual_full 写、window run 不写）；`config_admin` 校验

## 5. 文档与知识页（按 /fenix-docs 开工）

- [ ] 5.1 `spec/knowledge/domains/code-review-lane/review-full-cadence.md`（新建，knowledge 头 `capability=review-full-cadence rev=1 sources=spec/changes/add-review-full-cadence`）：配置键与回退、到期判定、覆盖完整水位、首夜一次性全仓、与 scope 两档 / manual_full 的分工、代码锚点段；`_domain.md` 能力表登记；`spec/knowledge/index.md` 的 code-review-lane 能力数 22 → 23 并更新时间；`code-review-agent.md` 的 scope 规则处补一句「window 档按 full_every_days 周期到期改跑全仓」
- [ ] 5.2 `docs/help/reference/09-config.md` + `docs/help/en/reference/09-config.md`：`admin.code_review` 段增 `full_every_days`；`docs/help/guides/08-dashboard.md` + `docs/help/en/guides/08-dashboard.md`：质量页代码质量卡增「全仓兜底周期」说明；中英同批，随后按 /fenix-docs 交付清单再生成 llms.txt 与 manifest.json 并跑 docs-lint
