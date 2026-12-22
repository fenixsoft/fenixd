## Deliverables

```yaml
- path: core/config.py
  kind: modify
- path: core/code_review.py
  kind: modify
- path: core/admin_monitor.py
  kind: modify
- path: core/agent_runner/maintenance_runs.py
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

- [x] 1.1 `core/config.py`：`get_code_review_config` 段增 `full_every_days`（int 或数字串，正整数原样、`0` 关闭；缺省 `7`；非法回退缺省并沿既有配置告警通道留痕）；`.fenix/config.template.yaml` 的 `admin.code_review` 注释段增该键说明（缺省 7、0 关闭、仅 scope=window 生效）
- [x] 1.2 `core/code_review.py`：`save_code_review_state` 增可选参 `last_full_at`（ISO 串），写入 `last_full_run_at` 且不复位既有 `last_run_date` / `last_run_at`；`read_code_review_state` 原样透出；新增纯函数 `full_cadence_due(state, every_days, now=None) -> tuple[bool, int|None]`（缺失或本地日历日差 ≥ N 为到期，返回距上次全仓天数）

## 2. 检查点分流与水位推进

- [x] 2.1 `core/admin_monitor.py`：`_collect_code_review_checkpoint_manifest(cr_cfg)` 在 `scope=window` 且 `full_every_days` 非 0 时调用 `full_cadence_due`；到期则本次按全仓档收集（等价于临时 `scope=full`），日志标注 `full_cadence_due=true, days_since_full=<n>`（水位缺失的首夜态记 `days_since_full=none`）；未到期行为逐字节不变；`scope=full` 不判定。判定落在共享收集函数内，该函数被每日检查点与早退即时接管两条路径共享调用——接管路径继承同一到期口径（到期时接管清单按全仓收集剃余，宁多勿漏），两侧行为均须有测试锁定
- [x] 2.2 `core/agent_runner/maintenance_runs.py`：`run_code_review` 收尾段在**快照核销解锁的同一判定点**（覆盖完整性守卫解锁、全仓核销分支走完处）调 `save_code_review_state(..., last_full_at=<收尾时刻>)` 写水位。该单源天然覆盖全部全仓档形态——`manual_full` 主 run、scheduled 全仓档主 run（`window_start=None`）、锚续审链与 429/stall/零产物重派链的链式累计完整收尾（链守卫解锁即写）；window 档 run（`window_start` 非 None、只增不核销）与 error 收场 / 覆盖锁定收尾不经过解锁分支，自然不写。MUST NOT 在消费侧（admin_monitor / Fenix Harness 的 manual worker）重复判定——覆盖解锁判定唯一实现点在本收尾段（既有架构约定「消费侧 admin_monitor 不重复核销解锁」）；`resume_of` 语义是「本 run 续审自谁」的回链（锚续审链尾 run 恒非空），MUST NOT 用作链尾识别或写水位条件

## 3. 设置页

- [x] 3.1 `core/dashboard/data/config_admin.py`：`admin.code_review.full_every_days` 缺省登记、合并视图、校验（非正整数且非 0 拒绝）；`core/dashboard/static/src/services/dashboard.ts` 的 `code_review` 接口增 `full_every_days?: number`
- [x] 3.2 `core/dashboard/static/src/pages/settings/components/QualityPanel.tsx` + locales：审查范围下拉下增「全仓兜底周期（天）」数字框（0 = 关闭），`scope=window` 时可编辑、`full` 时禁用并注明不适用；回填缺省 7，`handleSave` 序列化

## 4. 测试

- [x] 4.1 `tests/test_review_full_cadence.py`：配置读取（缺省 7、0、正整数、非法回退 + 告警）；`full_cadence_due` 四态（缺失、差 6 天未到期、差 7 天到期、0 关闭恒不到期）；检查点分流（到期按全仓收集且日志含 `full_cadence_due`（含首夜 `days_since_full=none` 形态），未到期逐字节不变，scope=full 不判定，接管路径继承同一到期口径）；水位推进（全仓完整写、早退续审补齐写、缺口未收敛不写、error 不写、manual_full 写、window run 不写）；`config_admin` 校验

## 5. 文档与知识页（按 /fenix-docs 开工）

- [x] 5.1 `spec/knowledge/domains/code-review-lane/review-full-cadence.md`（新建，knowledge 头 `capability=review-full-cadence rev=1 sources=spec/changes/add-review-full-cadence`）：配置键与回退、到期判定、覆盖完整水位、首夜一次性全仓、与 scope 两档 / manual_full 的分工、代码锚点段；`_domain.md` 能力表登记；`spec/knowledge/index.md` 的 code-review-lane 能力数 22 → 23 并更新时间；`code-review-agent.md` 的 scope 规则处补一句「window 档按 full_every_days 周期到期改跑全仓」
- [x] 5.2 `docs/help/reference/09-config.md` + `docs/help/en/reference/09-config.md`：`admin.code_review` 段增 `full_every_days`；`docs/help/guides/08-dashboard.md` + `docs/help/en/guides/08-dashboard.md`：质量页代码质量卡增「全仓兜底周期」说明；中英同批，随后按 /fenix-docs 交付清单再生成 llms.txt 与 manifest.json 并跑 docs-lint
